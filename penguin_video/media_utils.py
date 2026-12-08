"""Checked FFmpeg/FFprobe invocations and normalized metadata."""

import json
import math
import shutil
import subprocess
from fractions import Fraction
from pathlib import Path

from .config import Settings
from .io_utils import PipelineError, temporary_output


def number(value, default: float = 0.0) -> float:
    try:
        result = float(Fraction(str(value)))
        return result if math.isfinite(result) else default
    except (ValueError, TypeError, ZeroDivisionError, OverflowError):
        return default


def parse_probe(payload: dict) -> dict:
    fmt = payload.get("format", {})
    container_duration = number(fmt.get("duration"))
    video, audio = None, None
    for stream in payload.get("streams", []):
        duration = number(stream.get("duration")) or (
            number(stream.get("duration_ts")) * number(stream.get("time_base"))
        ) or container_duration
        if stream.get("codec_type") == "video" and video is None and not stream.get("disposition", {}).get("attached_pic"):
            rotation = next((side["rotation"] for side in stream.get("side_data_list", []) if "rotation" in side),
                            stream.get("tags", {}).get("rotate", 0))
            rotation = int(number(rotation)) % 360
            width, height = stream.get("width", 0), stream.get("height", 0)
            display_width, display_height = (height, width) if rotation in (90, 270) else (width, height)
            fps = number(stream.get("avg_frame_rate")) or number(stream.get("r_frame_rate"))
            nominal = number(stream.get("r_frame_rate"))
            sar = stream.get("sample_aspect_ratio") or "1:1"
            pixel_ratio = number(sar.replace(":", "/"), 1) or 1
            aspect = (width * pixel_ratio / height) if width and height else 0
            if aspect and rotation in (90, 270):
                aspect = 1 / aspect
            video = {
                "index": stream.get("index", 0), "duration_s": duration,
                "width": width, "height": height, "display_width": display_width,
                "display_height": display_height, "aspect_ratio": aspect,
                "fps": fps, "nominal_fps": nominal, "variable_fps_suspected": bool(fps and nominal and abs(fps - nominal) > 0.05),
                "codec": stream.get("codec_name"), "pixel_format": stream.get("pix_fmt"),
                "rotation": rotation, "sar": sar,
            }
        if stream.get("codec_type") == "audio" and audio is None:
            audio = {
                "index": stream.get("index", 0), "duration_s": duration,
                "codec": stream.get("codec_name"), "sample_rate": int(number(stream.get("sample_rate"))),
                "channels": stream.get("channels", 0),
            }
    return {
        "duration_s": container_duration or max((stream["duration_s"] for stream in (video, audio) if stream), default=0),
        "format": fmt.get("format_name"), "video": video, "audio": audio,
    }


class Media:
    def __init__(self, settings: Settings, root: Path):
        self.executables = {}
        for name, configured in settings["tools"].items():
            path = Path(configured)
            local = path if path.is_absolute() else root / path
            fallback = sorted((root / ".tools/ffmpeg").glob(f"*/bin/{name}.exe"))
            bundled = root / ".tools" / f"{name}.exe"
            executable = str(local.resolve()) if local.is_file() else shutil.which(configured)
            if not executable and configured == name:
                executable = next((str(candidate.resolve()) for candidate in (bundled, *fallback)
                                   if candidate.is_file()), None)
            self.executables[name] = executable

    def run(self, name: str, args: list, *, cwd: Path | None = None, timeout: int = 900):
        executable = self.executables[name]
        if not executable:
            raise PipelineError(f"{name} not found. Install FFmpeg with FFprobe or set PENGUIN_{name.upper()}.")
        try:
            result = subprocess.run([executable, *(str(arg) for arg in args)], cwd=cwd,
                                    capture_output=True, encoding="utf-8", errors="replace", timeout=timeout, check=False)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise PipelineError(f"{name}: {exc}") from exc
        if result.returncode:
            diagnostic = (result.stderr or result.stdout).strip()[-3000:]
            raise PipelineError(f"{name} exited with {result.returncode}: {diagnostic}")
        return result

    def ffmpeg(self, args: list, *, cwd: Path | None = None, timeout: int = 900):
        return self.run("ffmpeg", ["-hide_banner", "-nostdin", *args], cwd=cwd, timeout=timeout)

    def probe(self, path: Path) -> dict:
        result = self.run("ffprobe", ["-v", "error", "-show_streams", "-show_format", "-of", "json", path])
        try:
            return parse_probe(json.loads(result.stdout))
        except (ValueError, TypeError) as exc:
            raise PipelineError(f"Cannot parse FFprobe output for {path}: {exc}") from exc

    def decode(self, path: Path, video: bool = True, audio: bool = True) -> None:
        maps = (["-map", "0:V:0"] if video else []) + (["-map", "0:a:0"] if audio else [])
        self.ffmpeg(["-v", "error", "-xerror", "-i", path, *maps, "-f", "null", "-"])

    def frame(self, source: Path, output: Path, seconds: float) -> None:
        with temporary_output(output) as temp:
            self.ffmpeg(["-v", "error", "-y", "-ss", f"{max(0, seconds):.6f}", "-i", source,
                         "-map", "0:V:0", "-frames:v", "1", "-update", "1", temp])

    def features(self) -> dict:
        encoder_text = self.ffmpeg(["-encoders"], timeout=30).stdout
        filter_text = self.ffmpeg(["-filters"], timeout=30).stdout
        encoders = {words[1] for line in encoder_text.splitlines() if len(words := line.split()) > 1}
        filters = {words[1] for line in filter_text.splitlines() if len(words := line.split()) > 1}
        return {
            "encoders": {name: name in encoders for name in ("libx264", "aac", "libmp3lame")},
            "filters": {name: name in filters for name in
                        ("ass", "xfade", "zoompan", "sidechaincompress", "loudnorm", "blackdetect", "freezedetect", "silencedetect")},
        }
