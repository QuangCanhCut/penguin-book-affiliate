"""Read settings and validate overrides before starting any production work."""

import os
import re
from pathlib import Path

from .io_utils import PipelineError, read_json
from .paths import resolve_repo

Settings = dict
DEFAULT_CONFIG = Path(__file__).resolve().parent.parent / "config/video_settings.json"
PRESETS = ("ultrafast", "superfast", "veryfast", "faster", "fast", "medium", "slow", "slower", "veryslow", "placebo")


def _merge(base: dict, override: dict, prefix: str = "") -> dict:
    if not isinstance(override, dict):
        raise PipelineError(f"{prefix or 'Config'} must be an object")
    result = base.copy()
    for key, value in override.items():
        label = f"{prefix}.{key}" if prefix else key
        if key not in base:
            raise PipelineError(f"Unknown setting: {label}")
        default = base[key]
        if isinstance(default, dict):
            result[key] = _merge(default, value, label)
        elif (type(default) is float and type(value) in (int, float)) or (
            type(default) is int and type(value) in (int, float) and label in _FRACTIONAL
        ) or type(default) is type(value):
            result[key] = value
        else:
            raise PipelineError(f"Wrong type for setting {label}: {value!r}")
    return result


_FRACTIONAL = {
    "video.target_min_s", "video.target_max_s", "video.fade_in_s", "video.fade_out_s",
    "audio.loudness_lufs", "audio.ducking.ratio", "audio.ducking.attack_ms",
    "audio.ducking.release_ms", "subtitles.outline", "subtitles.shadow",
    "audio_first.min_duration_s", "audio_first.max_duration_s",
    "audio_first.preferred_scene_min_s", "audio_first.preferred_scene_max_s",
    "audio_first.silence_threshold_db", "audio_first.silence_min_s",
    "audio_first.energy_window_s", "audio_first.master_true_peak_db",
}


def load_settings(root: Path, config: Path | None = None, episode: Path | None = None) -> Settings:
    values = read_json(DEFAULT_CONFIG)
    if config is not None:
        values = _merge(values, read_json(config))
    if episode is not None and episode.is_file():
        override = read_json(episode)
        if not isinstance(override, dict) or set(override) & {"paths", "tools"}:
            raise PipelineError("Episode video_settings.json must be an object without paths/tools")
        values = _merge(values, override)
    for key in ("ffmpeg", "ffprobe"):
        values["tools"][key] = os.environ.get(f"PENGUIN_{key.upper()}", values["tools"][key])
    validate_settings(root, values)
    return values


def validate_settings(root: Path, settings: Settings) -> None:
    video, voice, audio = (settings[key] for key in ("video", "voice", "audio"))
    subs, timing, preview = (settings[key] for key in ("subtitles", "timeline", "preview"))
    audio_first = settings["audio_first"]
    checks = {
        "video dimensions (even, 9:16)": 72 <= video["width"] <= 2160 and video["width"] % 2 == 0
        and video["height"] * 9 == video["width"] * 16,
        "video.fps": 1 <= video["fps"] <= 120,
        "video.target_min_s/target_max_s": 0 < video["target_min_s"] <= video["target_max_s"],
        "video.fade_in_s/fade_out_s": all(0 <= video[k] <= 3 for k in ("fade_in_s", "fade_out_s")),
        "video.crop_policy": video["crop_policy"] in {"pad", "crop"},
        "preview.scale": 0.1 <= preview["scale"] <= 1,
        "encoder crf/preset": all(0 <= v["crf"] <= 51 and v["preset"] in PRESETS for v in (video, preview)),
        "voice.provider/segmentation": voice["provider"] in {"edge", "external"}
        and voice["segmentation"] in {"scene", "sentence"},
        "voice settings": bool(re.fullmatch(r"[\w-]+", voice["voice_id"]))
        and all(re.fullmatch(pattern, voice[key]) for key, pattern in (
            ("rate", r"[+-]\d{1,3}%"), ("pitch", r"[+-]\d{1,3}Hz"), ("volume", r"[+-]\d{1,3}%")))
        and -30 <= int(voice["rate"][:-1]) <= 30
        and 0 <= voice["pause_ms"] <= 30000 and 1 <= voice["retries"] <= 8 and 1 <= voice["timeout_s"] <= 120,
        "audio.sample_rate": audio["sample_rate"] in {44100, 48000},
        "audio gains": all(0 <= audio[key] <= 1 for key in ("music_gain", "speech_music_gain", "sfx_gain", "ambience_gain"))
        and audio["speech_music_gain"] <= audio["music_gain"],
        "audio loudness/fades": -35 <= audio["loudness_lufs"] <= -10
        and -9 <= audio["true_peak_db"] <= -1 and 0 <= audio["music_fade_s"] <= 5,
        "ducking settings": 0.00097563 <= audio["ducking"]["threshold"] <= 1
        and 1 <= audio["ducking"]["ratio"] <= 20 and 0.01 <= audio["ducking"]["attack_ms"] <= 2000
        and 0.01 <= audio["ducking"]["release_ms"] <= 9000,
        "subtitle style": bool(re.fullmatch(r"[^,{}\r\n\\]{1,80}", subs["font"]))
        and 8 <= subs["font_size"] <= 150 and 0 <= subs["outline"] <= 20 and 0 <= subs["shadow"] <= 20
        and all(re.fullmatch(r"#[a-fA-F0-9]{6}", subs[key]) for key in ("primary_color", "highlight_color", "outline_color"))
        and 12 <= subs["max_chars"] <= 60 and 1 <= subs["max_lines"] <= 2,
        "subtitles.safe_area": all(0 <= n < 0.5 for n in subs["safe_area"].values())
        and subs["safe_area"]["left"] + subs["safe_area"]["right"] < 0.65
        and subs["safe_area"]["top"] + subs["safe_area"]["bottom"] < 0.65,
        "timeline transitions/speed": timing["transition"] in {"cut", "crossfade"}
        and 0 <= timing["overlap_s"] <= timing["max_crossfade_s"] <= 1
        and 0.8 <= timing["min_speed"] <= 1 and 0 <= timing["max_hold_s"] <= 1,
        "tool names": all(name.strip() and "\0" not in name for name in settings["tools"].values()),
        "audio_first durations": 0 < audio_first["min_duration_s"] <= audio_first["max_duration_s"] <= 600
        and 0.5 <= audio_first["preferred_scene_min_s"] <= audio_first["preferred_scene_max_s"] <= 30,
        "audio_first silence/energy": -80 <= audio_first["silence_threshold_db"] <= -5
        and 0.05 <= audio_first["silence_min_s"] <= 5 and 0.1 <= audio_first["energy_window_s"] <= 2,
        "audio_first model/master": isinstance(audio_first["whisper_model"], str)
        and bool(audio_first["whisper_model"].strip())
        and isinstance(audio_first["normalize_master"], bool)
        and -9 <= audio_first["master_true_peak_db"] <= -0.5,
    }
    invalid = [label for label, passed in checks.items() if not passed]
    if invalid:
        raise PipelineError("Invalid settings: " + ", ".join(invalid))
    for path in (*settings["paths"].values(), subs["font_dir"]):
        resolve_repo(root, path)
