"""
dlib-based face detection provider.

Implements :class:`~opusclip.face_detection.base.FaceDetector` using the
classic dlib HOG+SVM frontal face detector + 68-point landmark shape predictor.

This replaces :class:`MediaPipeFaceDetector`. dlib reliably detects smaller or
farther faces (down to ~5% of frame area), whereas MediaPipe BlazeFace short-
range is trained on selfie/close-up only (~20% min face area, per Google's
model card), making it unsuitable for multi-person podcast/dialogue footage.

The required ``shape_predictor_68_face_landmarks.dat`` model (~95 MB) is
auto-downloaded from dlib.net on first use if not already present.

Mouth-open score is computed from landmark indices 51 and 57 (inner upper-lip vs
inner lower-lip) divided by face height in pixels — the same formula used by
``opusclip_v2_1_final.py``. This keeps ``speaking_mar`` (currently 0.05) on the
same scale it was originally calibrated against.
"""

import os
import urllib.request

import cv2

from .base import FaceDetector, FaceResult, VideoFrame
from ..exceptions import FaceDetectionError

# Lazy import dlib at runtime; module-level import would break in envs
# without dlib installed. The detector itself is the sole detector — no
# fallback to MediaPipe — but dlib must be available.
def _import_dlib():
    import dlib
    return dlib

# https://dlib.net/files/shape_predictor_68_face_landmarks.dat.bz2
_DLIB_MODEL_URL = (
    "http://dlib.net/files/shape_predictor_68_face_landmarks.dat.bz2"
)


class DlibFaceDetector(FaceDetector):
    """Face detector backed by dlib's HOG+SVM detector + 68-point predictor.

    Detects faces in a single video frame and computes a mouth-open score from
    landmark geometry (inner upper-lip vs inner lower-lip, normalized by face
    height) so that :class:`SmartDirector` can decide speaker activity.

    The model file is auto-downloaded and decompressed from dlib.net on first
    initialisation if not already present.

    Args:
        model_asset_path: Absolute or relative path to the
            ``shape_predictor_68_face_landmarks.dat`` model file.
        upsample_count: Number of times to upsample the image before running
            detection. Default 1 (required for catching smaller/farther faces).
        detection_threshold: dlib HOG detection score threshold. Default 0.0
            (keeps low-confidence detections, matching v2.1).
    """

    def __init__(
        self,
        model_asset_path: str,
        upsample_count: int = 1,
        detection_threshold: float = 0.0,
    ) -> None:
        """Load and initialise the dlib detector + shape predictor.

        Downloads and decompresses ``shape_predictor_68_face_landmarks.dat``
        automatically if it is not found at *model_asset_path*.

        Args:
            model_asset_path: Path to the ``.dat`` landmark model file.
            upsample_count: Up-sample count passed to ``detector.run()``.
            detection_threshold: Score threshold passed to ``detector.run()``.

        Raises:
            FaceDetectionError: If the model could not be found or downloaded.
        """
        if not os.path.exists(model_asset_path):
            print("Downloading shape_predictor_68_face_landmarks.dat (~95 MB) ...")
            try:
                bz2_path = model_asset_path + ".bz2"
                urllib.request.urlretrieve(_DLIB_MODEL_URL, bz2_path)
                self._decompress_bz2(bz2_path, model_asset_path)
                os.remove(bz2_path)
            except Exception as exc:
                raise FaceDetectionError(
                    f"dlib model not found: {model_asset_path!r} "
                    f"and auto-download failed: {exc}. "
                    "Download manually from: " + _DLIB_MODEL_URL
                ) from exc
            size_mb = os.path.getsize(model_asset_path) / 1_048_576
            print(f"  Downloaded ({size_mb:.1f} MB)")
            if size_mb < 10.0:
                raise FaceDetectionError(
                    f"Downloaded model file is suspiciously small ({size_mb:.1f} MB). "
                    "Expected ~95 MB. The file may be corrupted — "
                    "Try deleting it and running again."
                )

        # Verify existing model file is non-trivial
        cached_size = os.path.getsize(model_asset_path)
        if cached_size < 10_000_000:
            print(f"  [WARN] Model file is only {cached_size / 1_048_576:.1f} MB — may be corrupted.")

        dlib = _import_dlib()
        self._detector = dlib.get_frontal_face_detector()
        self._predictor = dlib.shape_predictor(model_asset_path)
        self._upsample = upsample_count
        self._threshold = detection_threshold

    @staticmethod
    def _decompress_bz2(bz2_path: str, out_path: str) -> None:
        """Decompress a bz2 file in-place without requiring patool."""
        import bz2
        with bz2.open(bz2_path, "rb") as f_in:
            with open(out_path, "wb") as f_out:
                f_out.write(f_in.read())

    def detect(self, frame: VideoFrame) -> list[FaceResult]:
        """Detect all faces in *frame* and return structured results.

        Args:
            frame: A video frame conforming to the :class:`VideoFrame` protocol
                (i.e. any object that exposes ``.shape`` and ``.tobytes()``).
                At runtime this is a ``numpy.ndarray`` in BGR format.

        Returns:
            A (possibly empty) list of :class:`FaceResult` objects, one per
            detected face, with pixel-space bounding boxes, landmarks, and a
            mouth-open score computed from landmark geometry.
        """
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        # The third tuple element (sub-dets) is discarded — same as v2.1.
        dets, _scores, _ = self._detector.run(gray, self._upsample, self._threshold)

        h, w = frame.shape[:2]
        results: list[FaceResult] = []

        for rect in dets:
            fw, fh = rect.width(), rect.height()
            # Mouth-open score from landmark 51 (inner upper-lip) and 57
            # (inner lower-lip), normalized by face height — identical to
            # opusclip_v2_1_final.py.
            shape = self._predictor(gray, rect)
            mar = abs(shape.part(51).y - shape.part(57).y) / max(fh, 1)

            px_landmarks = [(int(shape.part(i).x), int(shape.part(i).y)) for i in range(68)]

            results.append(
                FaceResult(
                    bbox=(int(rect.left()), int(rect.top()), int(fw), int(fh)),
                    landmarks=px_landmarks,
                    mouth_open_score=float(mar),
                )
            )

        return results

    def is_speaking(self, face: FaceResult) -> bool:
        """Return ``True`` if the face's mouth-open score exceeds a baseline threshold.

        .. note::
            This method provides a conservative, context-free estimate.
            :class:`~opusclip.face_detection.smart_director.SmartDirector`
            applies a configurable threshold (``speaking_mar`` from
            :class:`~opusclip.config.PipelineConfig`) rather than calling
            this method directly, which allows per-deployment calibration
            without changing the detector.

        Args:
            face: A detected face result.

        Returns:
            ``True`` when ``mouth_open_score > 0.05`` (a rough lower bound
            calibrated against dlib-scale MAR, matching v2.1).
        """
        return face.mouth_open_score > 0.05
