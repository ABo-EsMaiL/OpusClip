"""Tests for SmartDirector face-count-based logic (no active-speaker targeting)."""

import pytest

from opusclip.face_detection.smart_director import SmartDirector
from opusclip.face_detection.base import FaceResult


@pytest.fixture
def director() -> SmartDirector:
    return SmartDirector(
        vid_w=1920,
        vid_h=1080,
        src_crop_w=1080,
        fps=30.0,
        speaking_mar=0.3,
        min_face_area=0.003,
        debounce_s=0.3,
    )


@pytest.fixture
def face_centre() -> FaceResult:
    return FaceResult(bbox=(700, 200, 400, 500), landmarks=[], mouth_open_score=0.8)


# Edge-face at low mouth score — still counts as one valid face per
# the new logic; mouth-open score no longer affects mode selection.
@pytest.fixture
def silent_face() -> FaceResult:
    return FaceResult(bbox=(700, 200, 400, 500), landmarks=[], mouth_open_score=0.0)


class TestSmartDirectorInitialState:
    def test_initial_state_is_broll(self, director):
        assert director.state == SmartDirector.BROLL

    def test_initial_crop_centred(self, director):
        crop = director.update([])
        assert crop == 420


class TestSmartDirectorSingleFace:
    def test_one_face_triggers_solo_after_debounce(self, director, face_centre):
        for _ in range(20):
            director.update([face_centre])
        assert director.state == SmartDirector.SOLO

    def test_one_face_triggers_solo_regardless_of_mouth_score(self, director, silent_face):
        """1 visible face always → SOLO, even with mouth_open_score=0."""
        for _ in range(20):
            director.update([silent_face])
        assert director.state == SmartDirector.SOLO

    def test_crop_tracks_single_face(self, director):
        face = FaceResult(bbox=(800, 200, 400, 500), landmarks=[], mouth_open_score=0.8)
        for _ in range(30):
            director.update([face])
        crop = director.update([face])
        assert 0 <= crop <= 1920 - 1080


class TestSmartDirectorMultipleFaces:
    def test_two_faces_triggers_group(self, director):
        """2 valid faces → GROUP (provided they fit inside crop width with
        15% _GROUP_PADDING_RATIO safety margin)."""
        left = FaceResult(bbox=(100, 200, 300, 400), landmarks=[], mouth_open_score=0.3)
        right = FaceResult(bbox=(800, 200, 300, 400), landmarks=[], mouth_open_score=0.3)
        for _ in range(20):
            director.update([left, right])
        assert director.state == SmartDirector.GROUP

    def test_two_faces_too_spread_fall_back_to_broll(self, director):
        """Face centres span > 1080 / (1 + _GROUP_PADDING_RATIO=0.15) = ~939 —
        the crop window cannot fit both with safe padding → BROLL fallback."""
        far_left = FaceResult(bbox=(50, 200, 150, 180), landmarks=[], mouth_open_score=0.0)
        far_right = FaceResult(bbox=(1520, 200, 150, 180), landmarks=[], mouth_open_score=0.0)
        # left x ~ 125, right x ~ 1595, span = 1470 > 939, falls back to BROLL.
        for _ in range(20):
            director.update([far_left, far_right])
        assert director.state == SmartDirector.BROLL

    def test_two_silent_faces_triggers_group(self, director):
        """Mouth score irrelevant — 2 faces → GROUP (if they fit)."""
        left = FaceResult(bbox=(100, 200, 300, 400), landmarks=[], mouth_open_score=0.0)
        right = FaceResult(bbox=(800, 200, 300, 400), landmarks=[], mouth_open_score=0.0)
        for _ in range(20):
            director.update([left, right])
        assert director.state == SmartDirector.GROUP

    def test_two_identically_posed_faces_stay_group(self, director):
        """No more 'close together → SOLO' rule. Two faces → GROUP always,
        regardless of proximity."""
        left = FaceResult(bbox=(400, 200, 300, 400), landmarks=[], mouth_open_score=0.8)
        right = FaceResult(bbox=(480, 200, 300, 400), landmarks=[], mouth_open_score=0.8)
        for _ in range(20):
            director.update([left, right])
        assert director.state == SmartDirector.GROUP


class TestSmartDirectorTransitions:
    def test_solo_to_broll_after_hold(self, director, face_centre):
        for _ in range(20):
            director.update([face_centre])
        assert director.state == SmartDirector.SOLO
        for _ in range(30):
            director.update([])
        assert director.state == SmartDirector.BROLL

    def test_broll_to_solo_needs_debounce(self, director, face_centre):
        director.update([face_centre])
        assert director.state == SmartDirector.BROLL

    def test_solo_stays_during_brief_no_face(self, director, face_centre):
        for _ in range(20):
            director.update([face_centre])
        assert director.state == SmartDirector.SOLO
        for _ in range(5):
            director.update([])
        assert director.state == SmartDirector.SOLO


class TestSmartDirectorSmallFaces:
    def test_tiny_face_ignored(self, director):
        tiny = FaceResult(bbox=(700, 200, 10, 10), landmarks=[], mouth_open_score=0.8)
        for _ in range(20):
            director.update([tiny])
        assert director.state == SmartDirector.BROLL

    def test_large_face_accepted(self, director):
        large = FaceResult(bbox=(700, 200, 500, 600), landmarks=[], mouth_open_score=0.8)
        for _ in range(20):
            director.update([large])
        assert director.state == SmartDirector.SOLO


class TestSmartDirectorZeroDivision:
    def test_no_crash_on_empty_faces_after_solo(self, director, face_centre):
        for _ in range(20):
            director.update([face_centre])
        for _ in range(40):
            crop = director.update([])
            assert 0 <= crop <= 1920 - 1080

    def test_no_crash_on_single_face_always(self, director, face_centre):
        for _ in range(30):
            crop = director.update([face_centre])
            assert 0 <= crop <= 1920 - 1080


class TestSmartDirectorGroupCenter:
    def test_group_centers_between_faces(self, director):
        """GROUP mode: tx = (min(x) + max(x)) // 2 of all valid faces."""
        face1 = FaceResult(bbox=(200, 300, 100, 120), landmarks=[], mouth_open_score=0.5)
        face2 = FaceResult(bbox=(900, 300, 100, 120), landmarks=[], mouth_open_score=0.5)

        # face1 center = 250, face2 center = 550
        # span = 300 → with _GROUP_PADDING_RATIO 0.15 → 300 * 1.15 = 345 ≤ 1080 → GROUP
        # tx = (250 + 550) // 2 = 400
        for _ in range(20):
            director.update([face1, face2])
        assert director.state == SmartDirector.GROUP

        for _ in range(100):
            crop = director.update([face1, face2])

        # crop_start = 400 - 1080//2 = 400 - 540 = -140 → clamped to 0
        assert 0 <= crop <= 350


class TestSmartDirectorSpanBrollFallback:
    """Spec §3 padding check: when valid faces span wider than cw/(1+padding),
    fall back to BROLL to avoid cropping someone out or needing black bars."""

    def test_wide_span_fallback_solo_then_back(self, director):
        """SOLO → BROLL (brief gap) → SOLO — no crash."""
        face = FaceResult(bbox=(600, 200, 300, 400), landmarks=[], mouth_open_score=0.5)
        for _ in range(20):
            director.update([face])
        assert director.state == SmartDirector.SOLO
        for _ in range(30):
            director.update([])
        assert director.state == SmartDirector.BROLL
        for _ in range(20):
            director.update([face])
        assert director.state == SmartDirector.SOLO

    def test_solo_not_affected_by_span_check(self, director):
        """A single face far from centre — still SOLO; span rule is N/A for n=1."""
        far_right = FaceResult(
            bbox=(1500, 100, 200, 250), landmarks=[], mouth_open_score=0.5
        )
        for _ in range(20):
            director.update([far_right])
        assert director.state == SmartDirector.SOLO

    def test_three_faces_fit_inside_group(self, director):
        """3 faces, spread ≤ cw/(1+padding) → GROUP."""
        a = FaceResult(bbox=(200, 300, 100, 120), landmarks=[], mouth_open_score=0.3)
        b = FaceResult(bbox=(600, 300, 100, 120), landmarks=[], mouth_open_score=0.3)
        c = FaceResult(bbox=(1000, 300, 100, 120), landmarks=[], mouth_open_score=0.3)
        # centres: a=250, b=650, c=1050 → span=800 → 800*1.15=920 ≤ 1080 → GROUP
        for _ in range(20):
            director.update([a, b, c])
        assert director.state == SmartDirector.GROUP