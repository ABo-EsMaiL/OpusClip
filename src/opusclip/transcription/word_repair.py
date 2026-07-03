"""
Word-timestamp repair utility.

Whisper (and WhisperX's pre-alignment ASR pass) occasionally omits word-level
timestamps for a small number of words in a segment — usually very short
particles, especially in Arabic.

``fill_missing_words`` reconstructs timestamps **only** for words that fall
into the segment's leading gap (the silence before the first timestamped
word). Mid- or trailing-segment missing words are left untouched rather
than mis-placed.

Two historical bugs this corrects:
  * Duplicate-word detection used a ``set``, which collapsed identical
    words and missed genuine duplicates as missing. Replaced with a
    ``collections.Counter`` matched in order (decrementing) so a word that
    appears twice in the segment text but once in the timestamped words is
    correctly flagged as missing.
  * All missing words were interpolated into the leading gap, even when
    they were mid-/trailing-segment. This caused captions for mid-segment
    missing words to fire far too early. Now we only interpolate the
    subset of missing words that actually precede the first timestamped
    word in the original order; mid-/trailing-segment missing words are
    forgotten (we cannot reliably reconstruct their timing).
"""

from collections import Counter

from .base import TranscriptResult, WordInfo

# A segment is considered adequately covered when the number of timestamped
# words reaches at least this fraction of the total words in the segment text.
_COVERAGE_RATIO: float = 0.70

# Minimum silence required per missing word before attempting interpolation.
# Below this threshold the gap is too small to distribute reliably.
_MIN_SILENCE_PER_WORD_S: float = 0.05

# Probability assigned to reconstructed word entries. This value is lower than
# real ASR probabilities to signal that the timing was inferred, not measured.
_INFERRED_PROBABILITY: float = 0.60


def fill_missing_words(transcript: TranscriptResult) -> list[WordInfo]:
    """Recover word-level timestamps that Whisper omits from segment output.

    For each segment, if the ratio of timestamped words to total segment-text
    words falls below :data:`_COVERAGE_RATIO`, the function identifies missing
    words. Missing words that fall BEFORE the first timestamped word (in
    original segment order) get interpolated timestamps distributed over
    the leading gap. Mid- or trailing-segment missing words are dropped —
    we cannot reliably reconstruct their timing.

    Args:
        transcript: The raw :class:`TranscriptResult` from the transcription
            provider. Only ``segments`` are read; the top-level ``words`` list
            is rebuilt and returned.

    Returns:
        A flat, chronologically sorted list of :class:`WordInfo` objects
        combining both original and reconstructed entries.
    """
    result: list[WordInfo] = []

    for seg in transcript.segments:
        ts_words = seg.words
        txt_words = [w for w in seg.text.strip().split() if w]

        # Segment is adequately covered — use timestamped words as-is.
        if not txt_words or len(ts_words) >= len(txt_words) * _COVERAGE_RATIO:
            result.extend(ts_words)
            continue

        # Counter-based matching: decrement as we match each timestamped
        # word against the segment text in order. A duplicate in the text
        # that only occurs once in ts_words will still be flagged as
        # missing exactly once.
        ts_counts: Counter[str] = Counter(w.word.strip() for w in ts_words)
        # First index in txt_words that maps to a ts_word we still have
        # credit for. Anything strictly before this index is "leading-gap"
        # missing text.
        leading_missing: list[str] = []
        first_ts_idx: int | None = None
        for i, tw in enumerate(txt_words):
            key = tw
            if ts_counts.get(key, 0) > 0:
                ts_counts[key] -= 1
                if first_ts_idx is None:
                    first_ts_idx = i
                continue
            if first_ts_idx is None:
                leading_missing.append(tw)
            # else: mid-/trailing-segment missing word — drop silently.

        # Time available before the first known word in this segment.
        first_known_start = ts_words[0].start if ts_words else seg.end
        gap = first_known_start - seg.start

        if leading_missing and gap >= _MIN_SILENCE_PER_WORD_S * len(leading_missing):
            dt = gap / len(leading_missing)
            for i, mw in enumerate(leading_missing):
                clean_mw = mw.strip()
                if not clean_mw:
                    continue
                result.append(
                    WordInfo(
                        word=clean_mw,
                        start=round(seg.start + i * dt, 3),
                        end=round(seg.start + (i + 1) * dt, 3),
                        probability=_INFERRED_PROBABILITY,
                    )
                )

        result.extend(ts_words)

    return sorted(result, key=lambda w: w.start)
