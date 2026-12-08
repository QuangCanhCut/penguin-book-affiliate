"""Synthesize or import approved narration and measure the master clock."""

from __future__ import annotations

import asyncio
import math
import re
import shutil
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .config import Settings
from .io_utils import PipelineError, digest, read_json, sha256, temporary_output, write_json
from .media_utils import Media
from .models import EpisodeData
from .paths import EpisodePaths, resolve_repo


PREFERRED_VOICE = "vi-VN-HoaiMyNeural"
TICKS_PER_SECOND = 10_000_000
TIMING_TOLERANCE = 0.025
SENTENCE_BREAK = re.compile(r"(?<=[.!?…])\s+(?=[A-ZÀ-Ỹ0-9“‘(])")


def narration_parts(text: str, segmentation: str) -> list[str]:
    """Split at a sentence boundary without inserting or rewriting spoken text."""
    if not text.strip():
        return []
    if segmentation == "sentence":
        return SENTENCE_BREAK.split(text.strip())
    return [text]


def _duration(media: Media, path: Path) -> float:
    probe = media.probe(path)
    audio = probe.get("audio")
    duration = (audio.get("duration_s") or probe.get("duration_s")) if audio else None
    if not duration or not math.isfinite(duration) or duration <= 0:
        raise PipelineError(f"Missing or unusable narration audio: {path}")
    return float(duration)


def _wav(media: Media, source: Path, target: Path, rate: int) -> None:
    media.ffmpeg([
        "-v", "error", "-xerror", "-y", "-i", source, "-map", "0:a:0", "-vn",
        "-c:a", "pcm_s16le", "-ac", "1", "-ar", str(rate), target,
    ])


def _mp3(media: Media, source: Path, target: Path) -> None:
    media.ffmpeg([
        "-v", "error", "-xerror", "-y", "-i", source, "-map", "0:a:0", "-vn",
        "-c:a", "libmp3lame", "-q:a", "3", target,
    ])
    _duration(media, target)


def _publish(staged: Path, target: Path) -> None:
    if staged.resolve() != target.resolve():
        with temporary_output(target) as temp:
            shutil.copyfile(staged, temp)


def _seconds(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise PipelineError(f"{label} must be a finite non-negative number of seconds")
    return float(value)


def _validate_external_boundaries(values: Any, low: float, high: float, scene_id: str) -> list[dict]:
    if not isinstance(values, list):
        raise PipelineError(f"{scene_id}: boundaries must be a list")
    boundaries = []
    prior_start = low
    for value in values:
        if not isinstance(value, dict) or not isinstance(value.get("text"), str) or not value["text"].strip():
            raise PipelineError(f"{scene_id}: each boundary requires text")
        start = _seconds(value.get("start_s"), f"{scene_id} boundary start_s")
        end = _seconds(value.get("end_s"), f"{scene_id} boundary end_s")
        if not prior_start <= start < end <= high:
            raise PipelineError(f"{scene_id}: boundaries must be ordered and inside the speech window")
        kind = value.get("type", "WordBoundary")
        if kind not in {"WordBoundary", "SentenceBoundary", "MeasuredSegment"}:
            raise PipelineError(f"{scene_id}: unsupported boundary type: {kind!r}")
        boundaries.append({"text": value["text"], "start_s": start, "end_s": end, "type": kind})
        prior_start = start
    return boundaries


def _external_timing(paths: EpisodePaths, data: EpisodeData, plan: dict,
                     source: Path, duration: float) -> tuple[list[dict], list[str]]:
    sidecar = plan.get("timing_path")
    scene_plans = data.scenes
    if sidecar:
        raw = read_json(resolve_repo(paths.root, sidecar))
        if not isinstance(raw, dict):
            raise PipelineError("Voice timing sidecar must be a JSON object")
        if raw.get("script_revision", data.script["script_revision"]) != data.script["script_revision"]:
            raise PipelineError("Voice timing sidecar belongs to a different script revision")
        if "audio_sha256" in raw and raw["audio_sha256"] != sha256(source):
            raise PipelineError("Voice timing sidecar does not match the imported recording")
        entries = raw.get("scenes")
        if not isinstance(entries, list) or len(entries) != len(scene_plans):
            raise PipelineError("Voice timing sidecar must contain a window for each approved scene")
    elif len(scene_plans) == 1 and scene_plans[0]["narration"].strip():
        entries = [{"scene_id": scene_plans[0]["scene_id"], "start_s": 0, "end_s": duration,
                    "speech_start_s": 0, "speech_end_s": duration}]
    else:
        raise PipelineError("Imported voiceover requires edit_plan.voice.timing_path with measured scene windows")

    cursor = 0.0
    timings = []
    warnings = []
    for index, (scene, entry) in enumerate(zip(scene_plans, entries, strict=True)):
        scene_id = scene["scene_id"]
        text = scene["narration"]
        if not isinstance(entry, dict) or entry.get("scene_id") != scene_id:
            raise PipelineError(f"Voice timing sidecar expected {scene_id} at index {index}")
        low = _seconds(entry.get("start_s"), f"{scene_id} start_s")
        high = _seconds(entry.get("end_s"), f"{scene_id} end_s")
        if abs(cursor - low) > 0.001 or high <= cursor:
            raise PipelineError(f"{scene_id}: measured voice windows must be contiguous and positive")
        low = cursor
        if index == len(entries) - 1:
            if abs(high - duration) > TIMING_TOLERANCE:
                raise PipelineError("Measured scene windows do not span the imported audio duration")
            high = duration
        if high > duration or high <= low:
            raise PipelineError(f"{scene_id}: voice window exceeds the imported audio duration")
        bounds = []
        speech_low = speech_high = None
        if text.strip():
            speech_low = _seconds(entry.get("speech_start_s", low), f"{scene_id} speech_start_s")
            speech_high = _seconds(entry.get("speech_end_s", high), f"{scene_id} speech_end_s")
            if index == len(entries) - 1 and high < speech_high <= high + TIMING_TOLERANCE:
                speech_high = high
            if not low <= speech_low < speech_high <= high:
                raise PipelineError(f"{scene_id}: speech window must be inside the measured scene window")
            bounds = _validate_external_boundaries(entry.get("boundaries", []), speech_low, speech_high, scene_id)
            if not bounds:
                warnings.append(f"{scene_id}: imported recording has scene timing only, verify caption sync by listening")
        elif entry.get("speech_start_s") is not None or entry.get("speech_end_s") is not None or entry.get("boundaries"):
            raise PipelineError(f"{scene_id}: approved silent scene cannot contain speech boundaries")
        timings.append({"scene_id": scene_id, "text": text, "start_s": low, "end_s": high,
                        "speech_start_s": speech_low, "speech_end_s": speech_high, "boundaries": bounds})
        cursor = high
    return timings, warnings


def _import_voice(paths: EpisodePaths, data: EpisodeData, plan: dict,
                  media: Media, staging: Path, rate: int) -> tuple[Path, Path, list[dict], list[str]]:
    if not plan.get("path"):
        raise PipelineError("Set edit_plan.voice.path to an approved external recording")
    source = resolve_repo(paths.root, plan["path"])
    _duration(media, source)
    wav = staging / "voiceover.wav"
    _wav(media, source, wav, rate)
    if source == (paths.audio / "voiceover.wav").resolve():
        wav = source  # Preserve the original even when provided under the canonical name.
    duration = _duration(media, wav)
    timings, warnings = _external_timing(paths, data, plan, source, duration)
    mp3 = staging / "voiceover.mp3"
    if source == (paths.audio / "voiceover.mp3").resolve():
        mp3 = source
    else:
        _mp3(media, wav, mp3)
    return wav, mp3, timings, warnings


async def _edge_to_file(edge: Any, text: str, voice: dict, destination: Path) -> list[dict]:
    boundaries = []
    async with asyncio.timeout(voice["timeout_s"]):
        connection = edge.Communicate(
            text, voice["voice_id"], rate=voice["rate"], pitch=voice["pitch"], volume=voice["volume"],
            boundary="WordBoundary", max_retries=0,
        )
        with destination.open("wb") as stream:
            async for chunk in connection.stream():
                if chunk["type"] == "audio":
                    stream.write(chunk["data"])
                elif chunk["type"] in {"WordBoundary", "SentenceBoundary"}:
                    boundaries.append({"type": chunk["type"], "offset_ticks": chunk["offset"],
                                       "duration_ticks": chunk["duration"], "text": chunk["text"]})
    return boundaries


def _segment_key(text: str, voice: dict) -> str:
    return digest({"provider": "edge", "boundary_schema": 1, "text": text,
                   **{name: voice[name] for name in ("voice_id", "rate", "pitch", "volume")}})


def _discover_voice(voice: dict, scene_plans: list[dict], cache: Path) -> str:
    preferred = voice["voice_id"]
    if preferred != PREFERRED_VOICE:
        return preferred
    keys = [_segment_key(part, voice) for scene in scene_plans
            for part in narration_parts(scene["narration"], voice["segmentation"])]
    if all((cache / f"{key}.json").is_file() and (cache / f"{key}.mp3").is_file() for key in keys):
        return preferred

    async def listed_voice() -> str:
        import aiohttp
        import edge_tts
        from edge_tts.exceptions import EdgeTTSException

        try:
            catalog = await asyncio.wait_for(edge_tts.list_voices(), timeout=min(voice["timeout_s"], 5))
        except (EdgeTTSException, aiohttp.ClientError, TimeoutError, OSError, ValueError):
            return preferred  # Actual synthesis still verifies the configured voice and retries transient failures.
        available = sorted(item["ShortName"] for item in catalog
                           if item.get("Locale") == "vi-VN" and item.get("Gender") == "Female" and item.get("ShortName"))
        if preferred in available:
            return preferred
        if available:
            return available[0]
        raise PipelineError("Edge TTS lists no Vietnamese female voice. Import an approved recording or configure a voice ID.")

    try:
        return asyncio.run(listed_voice())
    except ImportError as exc:
        raise PipelineError("Install project dependencies to use Edge TTS, or import an approved recording") from exc


def _cached_segment(cache: Path, text: str, voice: dict, media: Media, force: bool) -> tuple[Path, list[dict]]:
    try:
        import aiohttp
        import edge_tts
        from edge_tts.exceptions import EdgeTTSException
    except ImportError as exc:
        raise PipelineError("Install project dependencies to use Edge TTS, or import an approved recording") from exc

    key = _segment_key(text, voice)
    mp3, metadata = cache / f"{key}.mp3", cache / f"{key}.json"
    if not force and mp3.is_file() and metadata.is_file():
        try:
            record = read_json(metadata)
            if isinstance(record, dict) and record.get("sha256") == sha256(mp3) and isinstance(record.get("events"), list):
                _duration(media, mp3)
                return mp3, record["events"]
        except (OSError, PipelineError, ValueError):
            pass  # An interrupted or damaged cache entry can be rebuilt from the approved text.

    async def retrieve(destination: Path) -> list[dict]:
        for attempt in range(voice["retries"] + 1):
            try:
                events = await _edge_to_file(edge_tts, text, voice, destination)
                _duration(media, destination)
                return events
            except (EdgeTTSException, aiohttp.ClientError, TimeoutError, OSError, PipelineError) as exc:
                if attempt >= voice["retries"]:
                    raise PipelineError(
                        f"Edge TTS failed with {voice['voice_id']} ({type(exc).__name__}). "
                        "Check the connection and voice availability or import an approved recording."
                    ) from exc
                await asyncio.sleep(min(2 ** attempt, 8))
        raise AssertionError("Unreachable retry loop")

    with temporary_output(mp3) as temporary:
        events = asyncio.run(retrieve(temporary))
    write_json(metadata, {"events": events, "sha256": sha256(mp3)})
    return mp3, events


def _events(raw: list[dict], offset: float, length: float) -> list[dict]:
    boundaries = []
    for event in raw:
        start = event["offset_ticks"] / TICKS_PER_SECOND
        end = start + event["duration_ticks"] / TICKS_PER_SECOND
        if not 0 <= start < end <= length + TIMING_TOLERANCE or start >= length:
            continue
        boundaries.append({"type": event["type"], "text": event["text"], "start_s": offset + start,
                           "end_s": offset + min(end, length)})
    return sorted(boundaries, key=lambda event: event["start_s"])


def _silence(target: wave.Wave_write, frames: int) -> None:
    while frames:
        count = min(frames, 65536)
        target.writeframesraw(b"\x00\x00" * count)
        frames -= count


def _append_wav(target: wave.Wave_write, source: Path, rate: int) -> int:
    with wave.open(str(source), "rb") as wav:
        if (wav.getframerate(), wav.getsampwidth(), wav.getnchannels()) != (rate, 2, 1):
            raise PipelineError(f"Unexpected normalized narration segment format: {source}")
        frames = wav.getnframes()
        while chunk := wav.readframes(65536):
            target.writeframesraw(chunk)
    return frames


def _synthesize(paths: EpisodePaths, data: EpisodeData, voice: dict, media: Media,
                staging: Path, rate: int, force: bool, cache_enabled: bool
                ) -> tuple[Path, Path, list[dict], list[str], str]:
    cache = (paths.audio if cache_enabled else staging) / "segments"
    cache.mkdir(parents=True, exist_ok=True)
    wav, mp3 = staging / "voiceover.wav", staging / "voiceover.mp3"
    cursor = 0
    timings = []
    warnings = []
    selected_voice = _discover_voice(voice, data.scenes, cache)
    if selected_voice != voice["voice_id"]:
        warnings.append(f"Edge lists {selected_voice} as available in place of {voice['voice_id']}; review the recording")
        voice = {**voice, "voice_id": selected_voice}
    with wave.open(str(wav), "wb") as mixed:
        mixed.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        for scene in data.scenes:
            scene_id = scene["scene_id"]
            text = scene["narration"]
            first_frame = cursor
            bounds = []
            parts = narration_parts(text, voice["segmentation"])
            for part in parts:
                part_mp3, events = _cached_segment(cache, part, voice, media, force)
                normalized = staging / "segment.wav"
                _wav(media, part_mp3, normalized, rate)
                measured = _duration(media, normalized)
                frames = _append_wav(mixed, normalized, rate)
                offset, length = cursor / rate, frames / rate
                if abs(length - measured) > TIMING_TOLERANCE:
                    raise PipelineError(f"{scene_id}: normalized segment duration disagrees with FFprobe")
                segment_bounds = _events(events, offset, length)
                if not segment_bounds:
                    segment_bounds = [{"type": "MeasuredSegment", "text": part,
                                       "start_s": offset, "end_s": offset + length}]
                    warnings.append(f"{scene_id}: Edge returned no usable boundaries for a segment, verify sync by listening")
                bounds.extend(segment_bounds)
                cursor += frames
            if parts:
                speech_start = bounds[0]["start_s"]
                speech_end = max(event["end_s"] for event in bounds)
                pause_frames = round((scene["pause_ms"] + voice["pause_ms"]) * rate / 1000)
            else:
                speech_start = speech_end = None
                pause_frames = round(scene["target_duration_s"] * rate)
            _silence(mixed, pause_frames)
            cursor += pause_frames
            timings.append({"scene_id": scene_id, "text": text, "start_s": first_frame / rate,
                            "end_s": cursor / rate, "speech_start_s": speech_start, "speech_end_s": speech_end,
                            "boundaries": bounds})
    length = _duration(media, wav)
    if abs(length - cursor / rate) > TIMING_TOLERANCE:
        raise PipelineError("Final WAV duration disagrees with measured scenes")
    _mp3(media, wav, mp3)
    return wav, mp3, timings, warnings, selected_voice


def _validate_voice(voice: dict) -> None:
    patterns = {"voice_id": r"[\w-]+", "rate": r"[+-]\d{1,3}%", "pitch": r"[+-]\d{1,3}Hz",
                "volume": r"[+-]\d{1,3}%"}
    for name, pattern in patterns.items():
        value = voice.get(name)
        if not isinstance(value, str) or not re.fullmatch(pattern, value):
            raise PipelineError(f"Invalid edit_plan.voice.{name}: {value!r}")
    for name, minimum, maximum in (("retries", 0, 8), ("timeout_s", 1, 120), ("pause_ms", 0, 30_000)):
        value = voice.get(name)
        if type(value) is not int or not minimum <= value <= maximum:
            raise PipelineError(f"edit_plan.voice.{name} must be an integer in [{minimum}, {maximum}]")
    if not -30 <= int(voice["rate"][:-1]) <= 30 or voice.get("segmentation") not in {"scene", "sentence"}:
        raise PipelineError("Voice requires scene/sentence segmentation and a rate between -30% and +30%")


def generate_voice(paths: EpisodePaths, data: EpisodeData, settings: Settings,
                   media: Media, force: bool = False) -> dict:
    """Create both narration formats and the verified source timing contract."""
    plan = data.edit.get("voice", {}) or {}
    voice = {**settings["voice"], **{key: val for key, val in plan.items() if val is not None}}
    provider = str(voice["provider"]).lower().replace("-", "_")
    external = bool(plan.get("path")) or provider in {"external", "import", "recorded"}
    if not external and provider not in {"edge", "edge_tts"}:
        raise PipelineError(f"Unsupported voice provider: {provider}")
    if not external:
        _validate_voice(voice)
    if not any(scene["narration"].strip() for scene in data.scenes):
        raise PipelineError("Approved episode contains no narration")
    paths.audio.mkdir(parents=True, exist_ok=True)
    (paths.audio / "segments").mkdir(exist_ok=True)
    rate = settings["audio"]["sample_rate"]
    source_path = resolve_repo(paths.root, plan["path"]) if external and plan.get("path") else None
    source_hash = sha256(source_path) if source_path and source_path.is_file() else None
    with TemporaryDirectory(prefix=".voice-", dir=paths.audio) as directory:
        staging = Path(directory)
        selected_voice = None
        if external:
            wav, mp3, timings, warnings = _import_voice(paths, data, plan, media, staging, rate)
        else:
            cache_enabled = settings.get("cache", {}).get("enabled", True)
            wav, mp3, timings, warnings, selected_voice = _synthesize(
                paths, data, voice, media, staging, rate, force, cache_enabled,
            )
        duration = _duration(media, wav)
        video = settings["video"]
        lower, upper = video["target_min_s"], video["target_max_s"]
        if not lower <= duration <= upper:
            warnings.append(f"Measured narration is {duration:.2f}s including pauses, outside {lower}–{upper}s")
        _publish(wav, paths.audio / "voiceover.wav")
        _publish(mp3, paths.audio / "voiceover.mp3")
        result = {
            "schema_version": 1, "script_revision": data.script["script_revision"],
            "provider": "external" if external else "edge", "voice_id": selected_voice,
            "source_sha256": source_hash, "duration_s": duration, "time_unit": "seconds",
            "scenes": timings, "warnings": list(dict.fromkeys(warnings)),
        }
        write_json(paths.audio / "voiceover_timestamps.json", result)
    return result
