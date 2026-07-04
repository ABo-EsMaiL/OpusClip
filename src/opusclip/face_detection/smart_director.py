"""
Smart crop director for vertical video reframing.

Maintains a smoothed horizontal position for the output crop window and
updates it each frame based on detected face positions.

State transitions (face-count based — never speaker-based):
  BROLL — 0 valid faces, drift toward centre. Also used as a fallback when
          2+ faces are spread too wide to fit inside the crop window with
          reasonable padding (no black bars / no cropping people out).
  SOLO  — exactly 1 valid face. Camera frames that one person.
  GROUP — 2 or more valid faces that physically fit inside the crop window.
          Camera frames the group based on face COUNT and POSITION only,
          never on who's speaking.

Hysteresis/debounce is preserved unchanged from v2.1 to prevent flicker on
momentary detection noise. The camera will not chase whichever speaker is
talking — that whole behaviour has been removed because it caused the crop
to jump between people mid-conversation.
"""

from dataclasses import dataclass

from .base import FaceResult


_ALPHA_SOLO: float = 0.07
_ALPHA_GROUP: float = 0.04
_ALPHA_BROLL: float = 0.012

_MAX_DX_RATIO: float = 0.04

# Safety padding applied to the face-span check before deciding a GROUP
# crop can fit everyone. 0.15 = 15% extra margin beyond the raw span
# between the leftmost and rightmost face.
_GROUP_PADDING_RATIO: float = 0.15


@dataclass(frozen=True, slots=True)
class _FacePoint:
    x: int
    y: int
    w: int
    h: int
    mar: float


class SmartDirector:
    """Frame-by-frame crop director for vertical video reframing.

    Mode selection is based purely on face COUNT (1 → SOLO, 2+ → GROUP,
    0 → BROLL). Mode selection is NEVER based on mouth-open score / active
    speaker targeting; that whole behavior has been removed.

    Args:
        vid_w: Source video width in pixels.
        vid_h: Source video height in pixels.
        src_crop_w: Width of the vertical crop window in source pixels.
        fps: Source video frame rate.
        speaking_mar: MAR threshold above which a face is 'actively speaking'.
            This argument is retained for API compatibility but is no longer
            used for camera decisions — mouth movement no longer affects
            which crop mode is chosen or who the crop targets.
        min_face_area: Minimum face area fraction. Smaller faces ignored.
        debounce_s: Seconds a state must persist before committing.
    """

    SOLO = 0
    GROUP = 1
    BROLL = 2

    def __init__(
        self,
        vid_w: int,
        vid_h: int,
        src_crop_w: int,
        fps: float,
        speaking_mar: float,
        min_face_area: float,
        debounce_s: float,
    ) -> None:
        self.vw = vid_w
        self.vh = vid_h
        self.cw = src_crop_w
        self.fps = fps
        # _mar_thr is retained for compatibility; the new decision logic
        # doesn't read it.
        self._mar_thr = speaking_mar
        self._area_thr = min_face_area
        self._hold_frames = max(1, int(fps * debounce_s))
        self._smooth_x = vid_w // 2
        self._state = self.BROLL
        self._hold_count = 0
        self._max_dx = max(1, int(src_crop_w * _MAX_DX_RATIO))

    @property
    def state(self) -> int:
        return self._state

    def _crop_start(self) -> int:
        return int(max(0, min(self._smooth_x - self.cw // 2, self.vw - self.cw)))

    def _get_valid_faces(self, faces: list[FaceResult]) -> list[_FacePoint]:
        frame_area = self.vw * self.vh
        valid: list[_FacePoint] = []
        for f in faces:
            x, y, bw, bh = f.bbox
            area_ratio = (bw * bh) / frame_area
            if area_ratio >= self._area_thr:
                valid.append(_FacePoint(x=x + bw // 2, y=y + bh // 2, w=bw, h=bh, mar=f.mouth_open_score))
        return valid

    def update(self, faces: list[FaceResult]) -> int:
        """Update the director state given this frame's detected faces.

        Args:
            faces: All detected faces in the current frame.

        Returns:
            The x-coordinate (pixels) of the left edge of the recommended
            crop window for this frame.
        """
        valid = self._get_valid_faces(faces)
        n = len(valid)

        if n == 0:
            desired = self.BROLL
        elif n == 1:
            desired = self.SOLO
        else:
            # 2+ faces: check whether they actually fit inside the crop window
            # with comfortable padding. If not, we cannot show everyone without
            # cropping someone out or needing padding — fall back to BROLL.
            xs = [fp.x for fp in valid]
            span = max(xs) - min(xs)
            if span * (1 + _GROUP_PADDING_RATIO) > self.cw:
                desired = self.BROLL
            else:
                desired = self.GROUP

        # Keep the EXISTING hysteresis/debounce mechanism unchanged — this part
        # already works correctly and prevents flicker on momentary detection
        # noise. Do not modify the hold_count / hold_frames logic below.
        if desired != self._state:
            self._hold_count += 1
            if self._hold_count >= self._hold_frames:
                self._state = desired
                self._hold_count = 0
        else:
            self._hold_count = max(0, self._hold_count - 2)

        # Target position — no more "active" vs "valid" distinction, just use
        # all currently valid faces.
        if self._state == self.SOLO:
            tx = valid[0].x if valid else self.vw // 2
            alpha = _ALPHA_SOLO
        elif self._state == self.GROUP:
            if valid:
                xs = [fp.x for fp in valid]
                tx = (min(xs) + max(xs)) // 2
            else:
                tx = self.vw // 2
            alpha = _ALPHA_GROUP
        else:
            tx = self.vw // 2
            alpha = _ALPHA_BROLL

        raw_dx = int(alpha * (tx - self._smooth_x))
        self._smooth_x += max(-self._max_dx, min(self._max_dx, raw_dx))
        return self._crop_start()
