import json
from pathlib import Path
from ..subprocess_utils import run_ffprobe
from .base import InputProvider, VideoMetadata
from ..input_validator import validate_video_path
from ..exceptions import InputValidationError


class LocalFileProvider(InputProvider):
    """Acquires a video from a local file path.

    Validates the path, extracts metadata via ffprobe, and returns the
    source path unchanged — no copy into the output directory. ffmpeg
    seek-based extractors accept any path, including files outside the
    output folder. Copying into the output dir would double the disk
    footprint for no benefit when the source is already accessible.
    """

    def acquire(self, source: str, output_dir: Path) -> VideoMetadata:
        """Validate the source path, extract metadata via ffprobe, return VideoMetadata.

        The source path is used in place — no copy is made into ``output_dir``.
        """
        src = validate_video_path(source)
        output_dir.mkdir(parents=True, exist_ok=True)
        probe = run_ffprobe([
            "-v", "quiet", "-print_format", "json",
            "-show_streams", "-show_format", str(src),
        ])
        data = json.loads(probe.stdout.decode("utf-8"))
        video_stream = next(
            (s for s in data.get("streams", []) if s.get("codec_type") == "video"), None
        )
        if not video_stream:
            raise InputValidationError(f"No video stream found in {source}")
        w = int(video_stream.get("width", 0))
        h = int(video_stream.get("height", 0))
        fps_str = video_stream.get("r_frame_rate", "0/1")
        if "/" in fps_str:
            num, den = fps_str.split("/")
            fps = float(num) / float(den) if float(den) != 0 else 0.0
        else:
            fps = float(fps_str)
        duration = float(data.get("format", {}).get("duration", 0))
        return VideoMetadata(path=src, width=w, height=h, fps=fps, duration=duration)
