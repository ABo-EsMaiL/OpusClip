from opusclip.transcription.base import TranscriptResult, TranscriptSegment, WordInfo
from opusclip.transcription.word_repair import fill_missing_words


def _make_seg(id: int, text: str, start: float, end: float, words: list[WordInfo]) -> TranscriptSegment:
    return TranscriptSegment(id=id, text=text, start=start, end=end, words=words)


class TestFillMissingWordsSuccess:
    def test_all_words_timestamped_no_change(self):
        seg = _make_seg(1, "Hello world", 0.0, 2.0, [
            WordInfo(word="Hello", start=0.0, end=0.5, probability=0.9),
            WordInfo(word="world", start=0.6, end=1.0, probability=0.85),
        ])
        transcript = TranscriptResult(segments=[seg], words=[], language="en", duration=2.0)
        result = fill_missing_words(transcript)
        assert len(result) == 2
        assert result[0].word == "Hello"

    def test_fills_missing_first_word(self):
        seg = _make_seg(1, "Hello world", 0.0, 2.0, [
            WordInfo(word="world", start=0.5, end=1.0, probability=0.85),
        ])
        transcript = TranscriptResult(segments=[seg], words=[], language="en", duration=2.0)
        result = fill_missing_words(transcript)
        assert len(result) == 2
        assert result[0].word == "Hello"
        assert result[0].start < result[1].start
        assert result[0].probability == 0.60

    def test_fills_multiple_missing_words(self):
        seg = _make_seg(1, "the quick brown fox", 0.0, 4.0, [
            WordInfo(word="fox", start=0.9, end=1.2, probability=0.85),
        ])
        transcript = TranscriptResult(segments=[seg], words=[], language="en", duration=4.0)
        result = fill_missing_words(transcript)
        assert len(result) == 4
        assert result[0].word == "the"
        assert result[1].word == "quick"
        assert result[2].word == "brown"
        assert result[3].word == "fox"

    def test_interpolation_timestamps_increase(self):
        seg = _make_seg(1, "a b c d", 0.0, 4.0, [
            WordInfo(word="d", start=0.9, end=1.2, probability=0.85),
        ])
        transcript = TranscriptResult(segments=[seg], words=[], language="en", duration=4.0)
        result = fill_missing_words(transcript)
        for i in range(len(result) - 1):
            assert result[i].start < result[i + 1].start

    def test_multiple_segments(self):
        segs = [
            _make_seg(1, "Hello world", 0.0, 2.0, [
                WordInfo(word="world", start=0.5, end=1.0, probability=0.85),
            ]),
            _make_seg(2, "Goodbye moon", 3.0, 5.0, [
                WordInfo(word="moon", start=3.5, end=4.0, probability=0.9),
            ]),
        ]
        transcript = TranscriptResult(segments=segs, words=[], language="en", duration=5.0)
        result = fill_missing_words(transcript)
        assert len(result) == 4

    def test_segment_with_no_timestamped_words(self):
        seg = _make_seg(1, "Hello world", 0.0, 2.0, [])
        transcript = TranscriptResult(segments=[seg], words=[], language="en", duration=2.0)
        result = fill_missing_words(transcript)
        assert len(result) == 2

    def test_empty_segment_text_skipped(self):
        seg = _make_seg(1, "", 0.0, 2.0, [])
        transcript = TranscriptResult(segments=[seg], words=[], language="en", duration=2.0)
        result = fill_missing_words(transcript)
        assert len(result) == 0

    def test_no_segments_returns_empty(self):
        transcript = TranscriptResult(segments=[], words=[], language="en", duration=0.0)
        result = fill_missing_words(transcript)
        assert result == []


class TestFillMissingWordsEdgeCases:
    def test_gap_too_small_skips_interpolation(self):
        seg = _make_seg(1, "a b", 0.0, 0.04, [
            WordInfo(word="b", start=0.03, end=0.04, probability=0.85),
        ])
        transcript = TranscriptResult(segments=[seg], words=[], language="en", duration=0.04)
        result = fill_missing_words(transcript)
        assert len(result) == 1
        assert result[0].word == "b"

    def test_words_already_covered_uses_existing(self):
        seg = _make_seg(1, "a b c", 0.0, 3.0, [
            WordInfo(word="a", start=0.0, end=0.3, probability=0.9),
            WordInfo(word="b", start=0.4, end=0.7, probability=0.85),
            WordInfo(word="c", start=0.8, end=1.2, probability=0.88),
        ])
        transcript = TranscriptResult(segments=[seg], words=[], language="en", duration=3.0)
        result = fill_missing_words(transcript)
        assert len(result) == 3
        for w in result:
            assert w.probability > 0.6

    def test_does_not_duplicate_existing_words(self):
        seg = _make_seg(1, "the the the", 0.0, 3.0, [
            WordInfo(word="the", start=0.0, end=0.3, probability=0.9),
            WordInfo(word="the", start=0.8, end=1.2, probability=0.88),
        ])
        transcript = TranscriptResult(segments=[seg], words=[], language="en", duration=3.0)
        result = fill_missing_words(transcript)
        assert len(result) == 2


class TestFillMissingWordsCounterDuplicateFix:
    """Spec §3 bug #1: duplicate words in segment text that occur fewer
    times in ts_words must be detected as missing — a ``set`` collapsed
    identical words and silently skipped genuine duplicates. A
    ``collections.Counter`` walked in order (decrementing) correctly
    identifies missing ones."""

    def test_duplicated_text_duplicated_ts_count_no_change(self):
        """2x 'the' in text, 2x 'the' in ts → no fill, just return ts."""
        seg = _make_seg(1, "the the", 0.0, 3.0, [
            WordInfo(word="the", start=0.0, end=0.3, probability=0.9),
            WordInfo(word="the", start=0.4, end=0.7, probability=0.9),
        ])
        transcript = TranscriptResult(segments=[seg], words=[], language="en", duration=3.0)
        result = fill_missing_words(transcript)
        assert len(result) == 2

    def test_mixed_dup_word_correctly_identified_in_leading(self):
        """'a the a the a' with 1 ts 'the' → coverage ratio 1/5 < 0.70
        triggers repair. Counter matching:
          txt[0]=a  → leading_missing (no 'a' available)
          txt[1]=the → consume, first_ts_idx=1
          txt[2]=a  → after first_ts_idx → drop
          txt[3]=the → ts_counts>0 → try consume (but already 0!) → drop
            Wait — ts_counts['the']=1, first match decrements to 0. So txt[3]
            has ts_counts=0, drop.
          txt[4]=a  → after first_ts_idx → drop
        leading_missing = ['a'] (only 1 leading 'a').
        """
        seg = _make_seg(1, "a the a the a", 0.0, 5.0, [
            WordInfo(word="the", start=0.2, end=0.4, probability=0.9),
        ])
        transcript = TranscriptResult(segments=[seg], words=[], language="en", duration=5.0)
        result = fill_missing_words(transcript)
        # 1 filled leading 'a' + 1 ts 'the' = 2 words
        assert len(result) == 2
        words_out = [w.word for w in result]
        # Filled 'a' comes first because its interpolated start (0.0..0.2)
        # is before the ts the (0.2..0.4); after sort-by-start it's first.
        assert words_out[0] == "a"
        assert words_out[-1] == "the"
        # The filled 'a' must lie in the leading gap (start ≤ ts the start).
        a = next(w for w in result if w.word == "a")
        the = next(w for w in result if w.word == "the")
        assert the.start >= a.start
        assert a.end <= the.start


class TestFillMissingWordsMiddleAndTrailingDropped:
    """Spec §3 bug #2: missing words that are mid- or trailing-segment
    must NOT be interpolated into the leading gap (that fires captions
    far too early). They are dropped silently."""

    def test_trailing_missing_word_not_placed_in_leading_gap(self):
        """'a b c' with only 'a' timestamped → 'b' and 'c' are after the first
        ts word ('a'), so they're mid/trailing — dropped. Result: just 'a'.
        """
        seg = _make_seg(1, "a b c", 0.0, 3.0, [
            WordInfo(word="a", start=0.0, end=0.3, probability=0.9),
        ])
        transcript = TranscriptResult(segments=[seg], words=[], language="en", duration=3.0)
        result = fill_missing_words(transcript)
        words_out = [w.word for w in result]
        # 'b' and 'c' drop because they appear AFTER the first ts word 'a'.
        # The leading-gap interpolation has nothing to fill (gap=0).
        assert words_out == ["a"]

    def test_middle_missing_after_first_ts_dropped(self):
        """'a b c d' with [a, c, d] timestamped → 'b' is between 'a' (first
        ts) and 'c', so it's mid-segment; dropped. Result: [a, c, d]."""
        seg = _make_seg(1, "a b c d", 0.0, 4.0, [
            WordInfo(word="a", start=0.0, end=0.3, probability=0.9),
            WordInfo(word="c", start=0.6, end=0.9, probability=0.9),
            WordInfo(word="d", start=1.0, end=1.3, probability=0.9),
        ])
        # coverage ratio = 3/4 = 0.75 ≥ 0.70 → no fill per coverage check.
        # So this segment won't enter the missing branch in current logic.
        # Use a segment where coverage triggers repair to confirm:
        seg = _make_seg(1, "a b c d e f", 0.0, 4.0, [
            WordInfo(word="a", start=0.0, end=0.3, probability=0.9),
            WordInfo(word="d", start=0.6, end=0.9, probability=0.9),
        ])
        # coverage = 2/6 = 0.33 < 0.70 → repair triggered
        # txt = [a,b,c,d,e,f]; Counter = {a:1, d:1}
        # txt[0]=a: match (first_ts_idx=0)
        # txt[1]=b: no match, first_ts_idx set → drop (mid)
        # txt[2]=c: no match, drop (mid)
        # txt[3]=d: match
        # txt[4]=e: no match, drop (trailing)
        # txt[5]=f: no match, drop (trailing)
        transcript = TranscriptResult(segments=[seg], words=[], language="en", duration=4.0)
        result = fill_missing_words(transcript)
        words_out = [w.word for w in result]
        assert words_out == ["a", "d"]

    def test_pure_trailing_missing_does_not_fire_caption(self):
        """'hello world' with just 'hello' timestamped → 'world' is trailing,
        not interpolated. Result is 1 word, not 2."""
        seg = _make_seg(1, "hello world", 0.0, 2.0, [
            WordInfo(word="hello", start=0.0, end=0.5, probability=0.9),
        ])
        transcript = TranscriptResult(segments=[seg], words=[], language="en", duration=2.0)
        result = fill_missing_words(transcript)
        assert len(result) == 1
        assert result[0].word == "hello"