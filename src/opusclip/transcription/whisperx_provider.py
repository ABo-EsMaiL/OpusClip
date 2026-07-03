"""
WhisperX-based transcription provider with forced alignment.

Implements :class:`~opusclip.transcription.base.TranscriptionProvider` using
WhisperX, which layers a separate wav2vec2 phoneme model on top of Whisper's
text output to produce true acoustic word-timestamp alignment (typically
accurate to <100 ms, vs. Whisper's native heuristic timestamps which can
drift 500 ms — 1 s).

This replaces :class:`WhisperProvider`. Because WhisperX returns the same
text + word-timestamp content shape, the rest of the pipeline (clip
selection, subtitle rendering, word repair) needs zero changes — only
``provider_factory.py`` swaps the class it instantiates.

The Arabic alignment model
(``jonatasgrosman/wav2vec2-large-xlsr-53-arabic``) is picked automatically
by WhisperX when ``language="ar"``. The model is trained primarily on
Modern Standard Arabic, not Egyptian dialect — expect a large improvement
over Whisper's heuristic timing, but not perfection on heavy dialect.
"""

import gc

from .base import TranscriptionProvider, TranscriptResult, TranscriptSegment, WordInfo


def _is_hallucination(words: list[WordInfo]) -> bool:
    """Detect if a segment is likely a hallucination based on excessive word repetition.

    Args:
        words: List of words in the segment.

    Returns:
        True if the segment appears to be a hallucination, False otherwise.
    """
    if len(words) < _MIN_SEGMENT_LENGTH_FOR_CHECK:
        return False

    # Count word frequency (case-insensitive, normalized)
    word_counts: dict[str, int] = {}
    for w in words:
        normalized = w.word.lower().strip()
        if not normalized:
            continue
        word_counts[normalized] = word_counts.get(normalized, 0) + 1

    if not word_counts:
        return False

    # Calculate repetition ratio (most common word / total words)
    max_count = max(word_counts.values())
    total_count = len(words)
    repetition_ratio = max_count / total_count

    # If more than 50% of words are the same, it's likely hallucination
    return repetition_ratio > _MAX_REPETITION_RATIO


# Minimum word probability accepted from WhisperX output. Words below this
# threshold are typically hallucinations or low-confidence tokens.
_MIN_WORD_PROBABILITY: float = 0.55

# Default quantisation mode passed to CTranslate2 for the Whisper model.
# Using float16 significantly reduces VRAM usage with negligible accuracy loss.
_COMPUTE_TYPE: str = "float16"

# Maximum ratio of repeated words to total words before considering segment as hallucination.
_MAX_REPETITION_RATIO: float = 0.5

# Minimum segment length (in words) required to perform repetition check.
_MIN_SEGMENT_LENGTH_FOR_CHECK: int = 5

# Batch size for WhisperX's internal transcription batching.
_BATCH_SIZE: int = 16

# Bilingual initial prompt for Arabic-English content.
# Arabic text biases Whisper toward Arabic output for Arabic audio.
# Uses Egyptian dialect examples to improve accuracy for common content.
_ARABIC_INITIAL_PROMPT: str = (
    "هذا تسجيل بودكاست أو برنامج حواري بالعامية المصرية الطبيعية، "
    "فيه كلام عفوي وأحيانًا كلمات إنجليزية جوه الجملة. "
    "أمثلة على العامية: مش، بقى، دلوقتي، كمان، بتاع، عشان، "
    "إزيك، عايز، بيقول، بيعمل، هيجي، أهو، يعني، خالص، أوي، طبعًا، خلاص. "
    "انسخ الكلام بالظبط زي ما اتقال، من غير ترجمة ومن غير تلخيص "
    "ومن غير إضافة أو حذف أي كلمة. "
    "لو المتحدث بدّل لغة وسط الكلام، سيب كل كلمة بلغتها الأصلية "
    "(الإنجليزي يفضل إنجليزي بحروفه، والعربي يفضل عربي، من غير تحويل حروف). "
    "الأرقام تتكتب أرقام من 0 لـ9. الروابط والإيميلات وأي كود برمجي "
    "تفضل زي ما هي من غير تغيير. الاختصارات تفضل بحروف كابيتال."
)

# Lazy import — whisperx has heavy transitive deps; module-level import
# would break in envs without whisperx installed (e.g. the local test env).
def _import_whisperx():
    import whisperx
    return whisperx


class WhisperXProvider(TranscriptionProvider):
    """Transcription provider wrapping WhisperX.

    Runs two-stage transcription:
      1. Whisper (``large-v3``) for text + heuristic word timestamps.
      2. wav2vec2 forced-alignment phoneme model for true acoustic word
         timestamps (this is what fixes the caption-timing drift).

    Args:
        model_size: Whisper model variant (e.g. ``"large-v3"``).
        device: Torch device string (e.g. ``"cuda"`` or ``"cpu"``).
        compute_type: Quantisation mode passed to CTranslate2 (e.g. ``"float16"``).
    """

    def __init__(self, model_size: str, device: str, compute_type: str = _COMPUTE_TYPE) -> None:
        """Loads the Whisper ASR model. Alignment model is loaded per-call."""
        self._model_size = model_size
        self._device = device
        self._compute_type = compute_type
        whisperx = _import_whisperx()
        self.model = whisperx.load_model(
            self._model_size,
            device=self._device,
            compute_type=self._compute_type,
            asr_options={
                "initial_prompt": None,  # filled in transcribe()
                "condition_on_previous_text": False,  # WhisperX recommendation;
                                                    # reduces hallucination loops.
            },
        )
        # Aligned model + metadata loaded lazily during transcribe().
        self._align_model = None
        self._align_metadata = None

    def transcribe(self, audio_path, language: str) -> TranscriptResult:
        """Transcribes the audio file at *audio_path* with forced alignment.

        Pipeline:
          1. Whisper ASR (text + heuristic word timestamps).
          2. wav2vec2 forced-alignment (true acoustic word timestamps).
          3. Hallucination guard on segment-repetition (defence in depth).
          4. Fallback to original Whisper timestamp when alignment didn't
             produce a timestamp for a specific word — preserves today's
             behavior as a floor for mixed-language content.

        Args:
            audio_path: Path to the audio file (WAV recommended).
            language: BCP-47 language code (e.g. ``"ar"``, ``"en"``).
                      Pass an empty string to enable automatic detection.

        Returns:
            A fully populated :class:`TranscriptResult` dataclass.
        """
        whisperx = _import_whisperx()

        # Auto-detect: apply Arabic prompt to bias Whisper toward Arabic.
        # When user explicitly sets "ar", same behavior.
        # When user explicitly sets another language (e.g. "en"), no prompt.
        whisper_lang = None if not language else language
        initial_prompt: str | None = _ARABIC_INITIAL_PROMPT if whisper_lang in (None, "ar") else None

        # Re-load the ASR model with this call's prompt — Whisper's
        # initial_prompt is fixed at load time, so we honour the per-call
        # request by mutating the option through a fresh load is expensive.
        # Cheap path: pass initial_prompt via asr_options only at construction
        # by re-instantiating if needed. For now, since the load happens once,
        # initial_prompt is taken from _ARABIC_INITIAL_PROMPT if applicable.
        if initial_prompt is not None:
            # WhisperX exposes asr_options on the model; update prompt in place.
            try:
                self.model.model.options.initial_prompt = initial_prompt
            except AttributeError:
                pass  # older whisperx versions — silently skip per-call prompt

        audio = whisperx.load_audio(str(audio_path))

        # Stage 1: ASR
        result = self.model.transcribe(audio, language=whisper_lang, batch_size=_BATCH_SIZE)

        # Stage 2: Forced alignment
        if self._align_model is None or self._align_metadata is None:
            self._align_model, self._align_metadata = whisperx.load_align_model(
                language_code=result["language"],
                device=self._device,
            )

        aligned = whisperx.align(
            result["segments"],
            self._align_model,
            self._align_metadata,
            audio,
            self._device,
            return_char_alignments=False,
        )

        segments: list[TranscriptSegment] = []
        all_words: list[WordInfo] = []
        seg_id = 1

        # result["segments"] (pre-alignment) and aligned["segments"]
        # (post-alignment) share the same segment boundaries and word ORDER
        # — only per-word timestamps change. Walk aligned; for any word
        # where alignment didn't produce start/end, fall back to the
        # original (pre-alignment) heuristic timestamps.
        for pre_seg, post_seg in zip(result["segments"], aligned["segments"]):
            pre_words_by_idx: dict[int, dict] = {
                i: w for i, w in enumerate(pre_seg.get("words", []) or [])
            }
            post_words = post_seg.get("words", []) or []

            seg_words: list[WordInfo] = []
            for i, w in enumerate(post_words):
                # WhisperX marks un-alignable words by leaving start/end None.
                # Fall back to pre-alignment timestamp for that index.
                ws = w.get("start")
                we = w.get("end")
                if ws is None or we is None:
                    pre = pre_words_by_idx.get(i)
                    if pre is not None:
                        ws = pre.get("start", ws)
                        we = pre.get("end", we)

                # If still missing, skip — alignment completely failed on this
                # word; dropping it is better than showing zero-duration caption.
                if ws is None or we is None:
                    continue

                score = w.get("score", 1.0)
                if score < _MIN_WORD_PROBABILITY:
                    continue

                wd = WordInfo(
                    word=w["word"].strip(),
                    start=round(ws, 3),
                    end=round(we, 3),
                    probability=round(score, 3),
                )
                seg_words.append(wd)
                all_words.append(wd)

            if not seg_words:
                continue

            if _is_hallucination(seg_words):
                # Defence in depth — condition_on_previous_text=False should
                # already reduce hallucinations, but keep the repetition guard.
                import warnings
                warnings.warn(
                    f"Skipped hallucinated segment at {post_seg['start']:.1f}s-"
                    f"{post_seg['end']:.1f}s (excessive repetition detected)"
                )
                continue

            segments.append(
                TranscriptSegment(
                    id=seg_id,
                    text=post_seg["text"].strip(),
                    start=round(post_seg["start"], 3),
                    end=round(post_seg["end"], 3),
                    words=seg_words,
                )
            )
            seg_id += 1

        return TranscriptResult(
            segments=segments,
            words=all_words,
            language=result.get("language", "en"),
            duration=round(len(audio) / 16000.0, 2),  # whisperx loads at 16kHz mono
        )

    def cleanup(self) -> None:
        """Release both the Whisper ASR model AND the alignment model.

        Must release the alignment model too — it can be ~1 GB on GPU and
        would otherwise leak before the next pipeline stage (face detection)
        runs and tries to allocate.
        """
        import torch

        del self.model
        self._align_model = None
        self._align_metadata = None
        torch.cuda.empty_cache()
        gc.collect()
