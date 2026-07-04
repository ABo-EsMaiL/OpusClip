"""
ASS Subtitle Builder module.
"""

from dataclasses import dataclass
from pathlib import Path
from .base import SubtitleRenderer, WordTiming
from .text_cleaner import clean_for_subtitle, is_arabic_text
from ..config import PipelineConfig
from ..fonts import FontManager

_NUMBER_COLOR = "&H0000FF00"
# ASS BBGGRR: &H0000FF00 = G=FF (pure green, R=00, B=00) — light/bright green for numerals.
_DEFAULT_COLOR = "&H00FFFFFF"
_CURRENT_COLOR = "&H0000FFFF"
_ARABIC_RTL = "\\rtl1"
# White outline colour override applied to numeric words via \3c so the
# border of the green number stands out against the dark back box.
_NUMBER_OUTLINE_COLOR = "&H00FFFFFF"
# Default style outline colour — kept as dark gray to give white text a
# visible edge on the dark back box. Numbers override this above.
_DEFAULT_OUTLINE_COLOR = "&H00333333"
# No subtitle advance — v2.1 uses raw Whisper timestamps with no offset
# and produces correct timing. Adding an advance creates zero-duration
# events when word gaps are smaller than the advance value.
_SUBTITLE_ADVANCE: float = 0.0

# Punctuation characters stripped from the FINAL burned-in subtitle text only
# (transcript JSON used by the LLM/clip-selector keeps normal punctuation).
# Both Latin and Arabic marks.
_BURN_PUNCT_CHARS = str.maketrans(
    "",
    "",
    "."   # period
    ","   # comma
    "!"   # exclamation
    "?"   # question
    ";"   # semicolon
    ":"   # colon
    '"'   # double quote
    "'"   # single quote / apostrophe
    "("   # left paren
    ")"   # right paren
    "،"   # Arabic comma
    "؛"   # Arabic semicolon
    "؟"   # Arabic question mark
    "…"   # ellipsis
    "«"   # left guillemet
    "»"   # right guillemet
    "–"   # en dash
    "—"   # em dash
)


@dataclass(frozen=True, slots=True)
class AssWord:
    text: str
    start: float
    end: float
    has_number: bool = False


def _contains_number(text: str) -> bool:
    return any(ch.isdigit() for ch in text)


class ASSSubtitleRenderer(SubtitleRenderer):
    """Generates professional Advanced SubStation Alpha (.ass) subtitle files."""

    def __init__(self, font_manager: FontManager):
        self.font_manager = font_manager

    def _sec2ass(self, sec: float, offset: float = 0.0) -> str:
        t = max(0.0, sec - offset)
        cs = int(round(t * 100))
        h = cs // 360000
        m = (cs % 360000) // 6000
        s = (cs % 6000) // 100
        c = cs % 100
        return f"{h}:{m:02d}:{s:02d}.{c:02d}"

    def _estimate_text_width(self, text: str, font_size: int) -> float:
        avg_char_width = font_size * 0.55
        return len(text) * avg_char_width

    def render(
        self,
        words: list[WordTiming],
        clip_start: float,
        clip_end: float,
        config: PipelineConfig,
        output_path: Path,
        title: str = "",
    ) -> Path:
        tw = int(config.target_height * 9 / 16)
        if tw % 2 != 0:
            tw += 1
        th = config.target_height

        # Smaller font + thicker outline so 5 words fit comfortably per line
        # without crowding, while the heavier outline keeps the white
        # text readable on the dark back box at the new smaller size.
        fs = max(16, int(th * 0.034))
        fs_hook = max(20, int(th * 0.040))
        outline = max(5, int(th * 0.0050))
        shadow = 2
        mv = int(th * 0.085)
        mv_hook = int(th * 0.045)
        spacing = -0.3
        font_ar = "Amiri"
        font_en = "Montserrat"

        header = (
            "[Script Info]\n"
            "ScriptType: v4.00+\n"
            f"PlayResX: {tw}\nPlayResY: {th}\n"
            "YCbCr Matrix: TV.601\n\n"
            "[V4+ Styles]\n"
            "Format: Name,Fontname,Fontsize,PrimaryColour,SecondaryColour,"
            "OutlineColour,BackColour,Bold,Italic,Underline,StrikeOut,"
            "ScaleX,ScaleY,Spacing,Angle,BorderStyle,Outline,Shadow,"
            "Alignment,MarginL,MarginR,MarginV,Encoding\n"
            f"Style: Ar,{font_ar},{fs},"
            f"&H00FFFFFF,&H000000FF,{_DEFAULT_OUTLINE_COLOR},&H66000000,"
            f"-1,0,0,0,100,100,{spacing:.1f},0,1,{outline},{shadow},2,20,20,{mv},1\n"
            f"Style: En,{font_en},{fs},"
            f"&H00FFFFFF,&H000000FF,{_DEFAULT_OUTLINE_COLOR},&H66000000,"
            f"-1,0,0,0,100,100,{spacing:.1f},0,1,{outline},{shadow},2,20,20,{mv},1\n"
            f"Style: Hook,{font_ar},{fs_hook},"
            f"&H001ADFFF,&H000000FF,{_DEFAULT_OUTLINE_COLOR},&H88000000,"
            f"-1,0,0,0,100,100,{spacing:.1f},0,1,{outline},{shadow},8,20,20,{mv_hook},1\n\n"
            "[Events]\n"
            "Format: Layer,Start,End,Style,Name,MarginL,MarginR,MarginV,Effect,Text\n"
        )

        events = ""
        clean_t = clean_for_subtitle(title)
        if clean_t:
            events += (
                f"Dialogue: 0,{self._sec2ass(clip_start, clip_start)},"
                f"{self._sec2ass(clip_start + 3, clip_start)},Hook,,0,0,0,,{clean_t}\n"
            )

        clip_ws: list[AssWord] = []
        for w in words:
            mid = (w.start + w.end) / 2.0
            if clip_start <= mid <= clip_end:
                txt = clean_for_subtitle(w.word.strip())
                # Strip punctuation from the FINAL burned-in subtitle text only.
                # Transcript used by the LLM and clip-selector is untouched.
                txt = txt.translate(_BURN_PUNCT_CHARS).strip()
                if txt:
                    clip_ws.append(AssWord(
                        text=txt, start=w.start, end=w.end,
                        has_number=_contains_number(txt),
                    ))

        if not clip_ws:
            output_path.write_text(header + events, encoding="utf-8")
            return output_path

        # Group words into lines: up to 5 per line (small font allows this)
        # or break on > 0.45s silence.
        lines, cur = [], [clip_ws[0]]
        for i in range(1, len(clip_ws)):
            gap = clip_ws[i].start - clip_ws[i - 1].end
            if len(cur) >= 5 or gap > 0.45:
                lines.append(cur)
                cur = []
            cur.append(clip_ws[i])
        if cur:
            lines.append(cur)

        for line in lines:
            n = len(line)
            line_text = " ".join(lw.text for lw in line)
            style = "Ar" if is_arabic_text(line_text) else "En"

            rtl_tag = _ARABIC_RTL if style == "Ar" else ""

            for i, word in enumerate(line):
                w_start = max(clip_start, word.start - _SUBTITLE_ADVANCE)
                w_end = line[i + 1].start if i < n - 1 else line[-1].end
                w_end = max(w_start, w_end - _SUBTITLE_ADVANCE)

                parts = []
                for j, lw in enumerate(line):
                    t = lw.text
                    if j == i:
                        if lw.has_number:
                            # Number — highlighted: green text + white outline
                            parts.append("{\\3c" + _NUMBER_OUTLINE_COLOR + "}{\\c" + _NUMBER_COLOR + "}" + t
                                         + "{\\c" + _DEFAULT_COLOR + "}{\\3c" + _DEFAULT_OUTLINE_COLOR + "}")
                        else:
                            parts.append("{\\c" + _CURRENT_COLOR + "}" + t + "{\\c" + _DEFAULT_COLOR + "}")
                    else:
                        if lw.has_number:
                            # Number — non-highlighted: green text + white outline
                            parts.append("{\\3c" + _NUMBER_OUTLINE_COLOR + "}{\\c" + _NUMBER_COLOR + "}" + t
                                         + "{\\c" + _DEFAULT_COLOR + "}{\\3c" + _DEFAULT_OUTLINE_COLOR + "}")
                        else:
                            parts.append(t)

                display = " ".join(parts)
                if rtl_tag:
                    display = f"{{{rtl_tag}}}{display}"
                ts = self._sec2ass(w_start, clip_start)
                te = self._sec2ass(w_end, clip_start)
                events += f"Dialogue: 0,{ts},{te},{style},,0,0,0,,{display}\n"

        output_path.write_text(header + events, encoding="utf-8")
        return output_path
