"""Stage 1 Audio Intelligence and Stage 5 master audio preparation for MODE B (Audio-first)."""

from __future__ import annotations

import array
import importlib.util
import json
import math
import re
import shutil
import wave
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .config import Settings
from .io_utils import PipelineError, read_json, sha256, temporary_output, write_json, write_text
from .media_utils import Media
from .models import EpisodeData
from .paths import EpisodePaths, relative, resolve_repo

SUPPORTED_AUDIO_EXTENSIONS = {".mp3", ".wav", ".m4a", ".flac", ".aac", ".ogg", ".opus", ".aiff"}
_SRT_TIME_RE = re.compile(r"(\d+):(\d\d):(\d\d)[,.](\d{3})")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _srt_timestamp(seconds: float) -> str:
    millis = max(0, round(seconds * 1000))
    total_s, ms = divmod(millis, 1000)
    total_m, sec = divmod(total_s, 60)
    hour, minute = divmod(total_m, 60)
    return f"{hour:02d}:{minute:02d}:{sec:02d},{ms:03d}"


def _parse_srt_time(value: str) -> float:
    match = _SRT_TIME_RE.fullmatch(value.strip())
    if not match:
        raise PipelineError(f"Invalid SRT timestamp: {value!r}")
    hour, minute, second, ms = (int(part) for part in match.groups())
    return hour * 3600 + minute * 60 + second + ms / 1000.0


def parse_srt(path: Path, max_duration_s: float | None = None) -> list[dict]:
    """Parse a UTF-8 SRT file into validated monotonic cue dicts."""
    raw = path.read_text(encoding="utf-8-sig").replace("\r\n", "\n").strip()
    if not raw:
        return []
    cues: list[dict] = []
    cursor = 0.0
    for block in re.split(r"\n\s*\n", raw):
        lines = [line.rstrip() for line in block.splitlines() if line.strip()]
        if len(lines) < 3 or " --> " not in lines[1]:
            raise PipelineError(f"Malformed SRT cue block in {path.name}: {block!r}")
        start_str, end_str = lines[1].split(" --> ", 1)
        start_s = _parse_srt_time(start_str)
        end_s = _parse_srt_time(end_str.split()[0])
        if end_s <= start_s or start_s < cursor - 0.005:
            raise PipelineError(f"Invalid or overlapping SRT timestamps in {path.name}: {start_s:.3f} -> {end_s:.3f}")
        if max_duration_s is not None and end_s > max_duration_s + 0.1:
            raise PipelineError(f"SRT cue exceeds audio duration ({max_duration_s:.3f}s): {end_s:.3f}s")
        start_s = max(cursor, start_s)
        if max_duration_s is not None:
            end_s = min(end_s, max_duration_s)
        text = " ".join(lines[2:]).strip()
        if text and end_s > start_s:
            cues.append({"start_s": round(start_s, 3), "end_s": round(end_s, 3), "text": text, "words": []})
            cursor = end_s
    return cues


def write_transcript_srt(path: Path, segments: list[dict]) -> None:
    """Write standard UTF-8 SRT captions from timed segments."""
    lines: list[str] = []
    for index, seg in enumerate(segments, 1):
        text = str(seg.get("text", "")).strip()
        if not text:
            continue
        lines.extend([
            str(index),
            f"{_srt_timestamp(float(seg['start_s']))} --> {_srt_timestamp(float(seg['end_s']))}",
            text,
            "",
        ])
    write_text(path, "\n".join(lines).rstrip() + ("\n" if lines else ""))


def import_source_audio(paths: EpisodePaths, audio_input: Path) -> Path:
    """Resolve a repo-local audio file or copy an external sound file into episode audio/."""
    resolved = audio_input.expanduser().resolve()
    if not resolved.is_file() or resolved.stat().st_size == 0:
        raise PipelineError(f"Missing or empty source audio file: {audio_input}")
    if resolved.suffix.lower() not in SUPPORTED_AUDIO_EXTENSIONS:
        raise PipelineError(
            f"Unsupported audio format {resolved.suffix!r}. Supported: {', '.join(sorted(SUPPORTED_AUDIO_EXTENSIONS))}"
        )
    root_resolved = paths.root.resolve()
    if resolved.is_relative_to(root_resolved):
        return resolved
    paths.audio.mkdir(parents=True, exist_ok=True)
    destination = paths.audio / f"master_source{resolved.suffix.lower()}"
    if not destination.is_file() or sha256(destination) != sha256(resolved):
        with temporary_output(destination) as temp:
            shutil.copyfile(resolved, temp)
    return destination


def _decode_pcm_16k_mono(media: Media, source: Path, target_wav: Path) -> None:
    media.ffmpeg([
        "-v", "error", "-xerror", "-y", "-i", source,
        "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", target_wav,
    ])


def _measure_energy_curve(pcm_wav: Path, window_s: float) -> tuple[list[dict], dict]:
    with wave.open(str(pcm_wav), "rb") as wf:
        rate = wf.getframerate()
        total_frames = wf.getnframes()
        raw = wf.readframes(total_frames)
    samples = array.array("h")
    samples.frombytes(raw)
    if not samples:
        raise PipelineError("Decoded PCM audio contains zero samples.")

    win_n = max(160, round(window_s * rate))
    hop_n = max(80, win_n // 2)
    windows: list[dict] = []
    pos = 0
    while pos < len(samples):
        chunk = samples[pos:pos + win_n]
        if not chunk:
            break
        sq = sum(s * s for s in chunk)
        rms = math.sqrt(sq / len(chunk)) / 32768.0
        peak = max(abs(s) for s in chunk) / 32768.0
        start_s = pos / rate
        end_s = min(len(samples) / rate, (pos + len(chunk)) / rate)
        windows.append({"start_s": round(start_s, 3), "end_s": round(end_s, 3), "rms": rms, "peak": peak})
        if pos + win_n >= len(samples):
            break
        pos += hop_n

    rms_values = sorted(row["rms"] for row in windows)
    p95 = rms_values[min(len(rms_values) - 1, max(0, math.floor(0.95 * (len(rms_values) - 1))))]
    scale = p95 if p95 > 1e-6 else max(rms_values[-1], 1e-6)
    for row in windows:
        row["intensity"] = round(min(1.0, row["rms"] / scale), 4)
        row["rms_dbfs"] = round(20 * math.log10(max(row["rms"], 1e-7)), 2)

    # Detect buildup, climax, drops, and quiet valleys strictly from measured intensity curve.
    climax_windows: list[dict] = []
    buildup_windows: list[dict] = []
    quiet_valleys: list[dict] = []
    energy_drops: list[dict] = []

    def _merge_runs(indices: list[int]) -> list[dict]:
        merged: list[dict] = []
        for idx in indices:
            win = windows[idx]
            if merged and win["start_s"] <= merged[-1]["end_s"] + 0.05:
                merged[-1]["end_s"] = win["end_s"]
                merged[-1]["peak_intensity"] = round(max(merged[-1]["peak_intensity"], win["intensity"]), 4)
            else:
                merged.append({"start_s": win["start_s"], "end_s": win["end_s"], "peak_intensity": win["intensity"]})
        return merged

    climax_idx = [i for i, w in enumerate(windows) if w["intensity"] >= 0.82]
    quiet_idx = [i for i, w in enumerate(windows) if w["intensity"] <= 0.22]
    climax_windows = _merge_runs(climax_idx)
    quiet_valleys = _merge_runs(quiet_idx)

    for i in range(2, len(windows)):
        prev = windows[i - 2]["intensity"]
        curr = windows[i]["intensity"]
        if curr - prev >= 0.28 and curr >= 0.55:
            buildup_windows.append({
                "start_s": windows[i - 2]["start_s"],
                "end_s": windows[i]["end_s"],
                "delta": round(curr - prev, 4),
            })
        elif prev - curr >= 0.30:
            energy_drops.append({"time_s": windows[i]["start_s"], "delta": round(curr - prev, 4)})

    summary = {
        "mean_intensity": round(sum(w["intensity"] for w in windows) / len(windows), 4),
        "p95_rms": round(p95, 6),
        "climax_windows": climax_windows,
        "buildup_windows": buildup_windows,
        "quiet_valleys": quiet_valleys,
        "energy_drops": energy_drops,
    }
    return windows, summary


def _measure_silences(media: Media, source: Path, threshold_db: float, min_s: float, duration_s: float) -> list[dict]:
    res = media.ffmpeg([
        "-v", "info", "-xerror", "-i", source, "-vn",
        "-af", f"silencedetect=n={threshold_db}dB:d={min_s}", "-f", "null", "-",
    ])
    silences: list[dict] = []
    open_start: float | None = None
    for line in res.stderr.splitlines():
        if m := re.search(r"silence_start:\s*([+-]?\d+(?:\.\d+)?)", line):
            open_start = max(0.0, float(m.group(1)))
        elif m := re.search(r"silence_end:\s*([+-]?\d+(?:\.\d+)?)(?:\s*\|\s*silence_duration:\s*([+-]?\d+(?:\.\d+)?))?", line):
            end_s = min(duration_s, float(m.group(1)))
            start_s = open_start if open_start is not None else max(0.0, end_s - float(m.group(2) or 0.0))
            if end_s > start_s:
                silences.append({
                    "start_s": round(start_s, 3),
                    "end_s": round(end_s, 3),
                    "duration_s": round(end_s - start_s, 3),
                })
            open_start = None
    if open_start is not None and duration_s > open_start + min_s * 0.5:
        silences.append({
            "start_s": round(open_start, 3),
            "end_s": round(duration_s, 3),
            "duration_s": round(duration_s - open_start, 3),
        })
    return silences


def _measure_loudness(media: Media, source: Path) -> dict:
    res = media.ffmpeg([
        "-loglevel", "info", "-xerror", "-i", source, "-vn",
        "-af", "volumedetect,loudnorm=I=-15:TP=-1.0:LRA=9:print_format=json", "-f", "null", "-",
    ])
    mean_match = re.findall(r"mean_volume:\s*([+-]?\d+(?:\.\d+)?)\s*dB", res.stderr)
    max_match = re.findall(r"max_volume:\s*([+-]?\d+(?:\.\d+)?)\s*dB", res.stderr)
    loud_matches = re.findall(r'\{\s*"input_i".*?\}', res.stderr, re.DOTALL)
    loud = json.loads(loud_matches[-1]) if loud_matches else {}

    def _f(val: Any) -> float | None:
        try:
            num = float(val)
            return round(num, 3) if math.isfinite(num) else None
        except (TypeError, ValueError):
            return None

    return {
        "mean_volume_db": _f(mean_match[-1]) if mean_match else None,
        "max_volume_db": _f(max_match[-1]) if max_match else None,
        "integrated_lufs": _f(loud.get("input_i")),
        "true_peak_dbtp": _f(loud.get("input_tp")),
        "loudness_range_lu": _f(loud.get("input_lra")),
    }


def _optional_librosa_metrics(pcm_wav: Path) -> dict:
    if importlib.util.find_spec("librosa") is None:
        return {
            "acoustic_backend": "ffmpeg_pcm_only",
            "tempo_bpm": None,
            "tempo_status": "unavailable_install_librosa",
            "beat_times_s": [],
            "onset_times_s": [],
            "spectral_centroid_mean_hz": None,
        }
    import librosa
    import numpy as np

    y, sr = librosa.load(str(pcm_wav), sr=16000, mono=True)
    tempo, beat_frames = librosa.beat.beat_track(y=y, sr=sr)
    tempo_val = float(np.asarray(tempo).reshape(-1)[0]) if np.size(tempo) else None
    beat_times = [round(float(t), 3) for t in librosa.frames_to_time(beat_frames, sr=sr)]
    onset_frames = librosa.onset.onset_detect(y=y, sr=sr)
    onset_times = [round(float(t), 3) for t in librosa.frames_to_time(onset_frames, sr=sr)]
    centroid = librosa.feature.spectral_centroid(y=y, sr=sr)
    centroid_mean = round(float(np.mean(centroid)), 2) if centroid.size else None
    return {
        "acoustic_backend": "ffmpeg_pcm+librosa",
        "tempo_bpm": round(tempo_val, 2) if tempo_val and math.isfinite(tempo_val) else None,
        "tempo_status": "measured_librosa",
        "beat_times_s": beat_times,
        "onset_times_s": onset_times[:250],
        "spectral_centroid_mean_hz": centroid_mean,
    }


def measure_acoustic_profile(media: Media, source: Path, settings: Settings, *, pcm_wav: Path | None = None) -> dict:
    """Measure objective duration, stream metadata, loudness, silences, energy envelope, and optional tempo."""
    probe = media.probe(source)
    audio = probe.get("audio")
    duration_s = float((audio or {}).get("duration_s") or probe.get("duration_s") or 0)
    if not audio or not math.isfinite(duration_s) or duration_s <= 0:
        raise PipelineError(f"Unusable or empty audio stream in {source}")
    media.decode(source, video=False)

    af = settings["audio_first"]
    loudness = _measure_loudness(media, source)
    silences = _measure_silences(media, source, af["silence_threshold_db"], af["silence_min_s"], duration_s)

    def _run_pcm(wav_path: Path) -> tuple[list[dict], dict, dict]:
        _decode_pcm_16k_mono(media, source, wav_path)
        windows, summary = _measure_energy_curve(wav_path, af["energy_window_s"])
        librosa_data = _optional_librosa_metrics(wav_path)
        return windows, summary, librosa_data

    if pcm_wav is not None:
        windows, summary, librosa_data = _run_pcm(pcm_wav)
    else:
        with TemporaryDirectory(prefix=".pcm-", dir=source.parent) as tmp:
            windows, summary, librosa_data = _run_pcm(Path(tmp) / "analysis_16k.wav")

    return {
        "duration_s": round(duration_s, 3),
        "sample_rate": audio.get("sample_rate"),
        "channels": audio.get("channels"),
        "codec": audio.get("codec"),
        "format": probe.get("format"),
        "loudness": loudness,
        "silences": silences,
        "energy_window_s": af["energy_window_s"],
        "energy_curve": windows,
        "energy_summary": summary,
        **librosa_data,
    }


def transcribe_audio(
    source_audio: Path,
    duration_s: float,
    *,
    backend: str = "auto",
    model_size: str = "small",
    language: str | None = None,
    transcript_path: Path | None = None,
) -> dict:
    """Transcribe locally with faster-whisper/whisper or load supplied transcript without ever inventing timings."""
    if transcript_path is not None:
        supplied = transcript_path.expanduser().resolve()
        if not supplied.is_file() or supplied.stat().st_size == 0:
            raise PipelineError(f"Missing or empty --transcript-path: {transcript_path}")
        suffix = supplied.suffix.lower()
        if suffix == ".srt":
            segments = parse_srt(supplied, duration_s)
            return {
                "status": "supplied_srt",
                "backend": "user_srt",
                "timing_granularity": "segment" if segments else "none",
                "language": language,
                "language_probability": None,
                "full_text": " ".join(s["text"] for s in segments).strip(),
                "segments": segments,
                "words": [],
                "warning": None,
            }
        if suffix == ".json":
            payload = read_json(supplied)
            if not isinstance(payload, dict) or not isinstance(payload.get("segments"), list):
                raise PipelineError("Supplied JSON transcript must be an object with a 'segments' list.")
            segments = []
            words = []
            for seg in payload["segments"]:
                start_s = float(seg["start_s"])
                end_s = float(seg["end_s"])
                text = str(seg.get("text", "")).strip()
                if end_s <= start_s or start_s < 0 or end_s > duration_s + 0.1:
                    raise PipelineError(f"Invalid supplied segment timestamps: {start_s} -> {end_s}")
                seg_words = []
                for w in seg.get("words", []):
                    ws, we = float(w["start_s"]), float(w["end_s"])
                    wt = str(w.get("word") or w.get("text") or "").strip()
                    if wt and ws < we:
                        item = {"word": wt, "start_s": round(ws, 3), "end_s": round(we, 3)}
                        seg_words.append(item)
                        words.append(item)
                if text:
                    segments.append({
                        "start_s": round(start_s, 3),
                        "end_s": round(min(end_s, duration_s), 3),
                        "text": text,
                        "words": seg_words,
                    })
            return {
                "status": "supplied_json",
                "backend": "user_json",
                "timing_granularity": "word" if words else ("segment" if segments else "none"),
                "language": payload.get("language", language),
                "language_probability": payload.get("language_probability"),
                "full_text": " ".join(s["text"] for s in segments).strip(),
                "segments": segments,
                "words": words,
                "warning": None,
            }
        if suffix == ".txt":
            text = supplied.read_text(encoding="utf-8-sig").strip()
            return {
                "status": "supplied_text_untimed",
                "backend": "user_txt",
                "timing_granularity": "none",
                "language": language,
                "language_probability": None,
                "full_text": text,
                "segments": [],
                "words": [],
                "warning": (
                    "Plain .txt transcript has no timestamps. Supply timed .srt/.json or install local ASR "
                    "(requirements-audio.txt) to obtain measured speech timestamps."
                ),
            }
        raise PipelineError(f"Unsupported --transcript-path extension {suffix!r}; use .srt, .json, or .txt")

    if backend in ("auto", "faster-whisper") and importlib.util.find_spec("faster_whisper") is not None:
        from faster_whisper import WhisperModel
        import numpy as np

        with wave.open(str(source_audio), "rb") as wf:
            pcm_bytes = wf.readframes(wf.getnframes())
        audio_arr = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0

        model = WhisperModel(model_size, device="cpu", compute_type="int8")
        raw_segments, info = model.transcribe(
            audio_arr,
            language=language,
            word_timestamps=True,
            vad_filter=True,
        )
        segments = []
        words = []
        for seg in raw_segments:
            text = (seg.text or "").strip()
            if not text:
                continue
            seg_words = []
            for w in getattr(seg, "words", None) or []:
                wt = (w.word or "").strip()
                if wt and w.end > w.start:
                    item = {"word": wt, "start_s": round(float(w.start), 3), "end_s": round(float(w.end), 3)}
                    seg_words.append(item)
                    words.append(item)
            segments.append({
                "start_s": round(max(0.0, float(seg.start)), 3),
                "end_s": round(min(duration_s, float(seg.end)), 3),
                "text": text,
                "words": seg_words,
            })
        return {
            "status": "transcribed",
            "backend": f"faster-whisper:{model_size}",
            "timing_granularity": "word" if words else ("segment" if segments else "none"),
            "language": getattr(info, "language", language),
            "language_probability": round(float(getattr(info, "language_probability", 0.0)), 4)
            if getattr(info, "language_probability", None) is not None else None,
            "full_text": " ".join(s["text"] for s in segments).strip(),
            "segments": segments,
            "words": words,
            "warning": None,
        }

    if backend in ("auto", "whisper") and importlib.util.find_spec("whisper") is not None:
        import whisper

        model = whisper.load_model(model_size)
        result = model.transcribe(str(source_audio), language=language, word_timestamps=True)
        segments = []
        words = []
        for seg in result.get("segments", []):
            text = str(seg.get("text", "")).strip()
            if not text:
                continue
            seg_words = []
            for w in seg.get("words", []):
                wt = str(w.get("word", "")).strip()
                if wt and float(w["end"]) > float(w["start"]):
                    item = {"word": wt, "start_s": round(float(w["start"]), 3), "end_s": round(float(w["end"]), 3)}
                    seg_words.append(item)
                    words.append(item)
            segments.append({
                "start_s": round(max(0.0, float(seg["start"])), 3),
                "end_s": round(min(duration_s, float(seg["end"])), 3),
                "text": text,
                "words": seg_words,
            })
        return {
            "status": "transcribed",
            "backend": f"whisper:{model_size}",
            "timing_granularity": "word" if words else ("segment" if segments else "none"),
            "language": result.get("language", language),
            "language_probability": None,
            "full_text": " ".join(s["text"] for s in segments).strip(),
            "segments": segments,
            "words": words,
            "warning": None,
        }

    return {
        "status": "unavailable",
        "backend": "none",
        "timing_granularity": "none",
        "language": None,
        "language_probability": None,
        "full_text": "",
        "segments": [],
        "words": [],
        "warning": (
            "No local ASR engine installed (faster-whisper / openai-whisper) and no --transcript-path supplied. "
            "Install optional dependencies via `pip install -r requirements-audio.txt` or pass `--transcript-path`."
        ),
    }


def _nearest_beat(t: float, beat_times: list[float], max_snap: float = 0.25) -> float:
    if not beat_times:
        return t
    best = min(beat_times, key=lambda b: abs(b - t))
    return best if abs(best - t) <= max_snap else t


def _phase_for_window(start_s: float, end_s: float, duration_s: float, stats: dict) -> str:
    if start_s < min(3.5, duration_s * 0.15):
        return "hook"
    if end_s > duration_s - min(4.0, duration_s * 0.15):
        return "outro" if stats["mean_energy"] <= 0.6 else "release"
    if stats["is_climax"]:
        return "climax"
    if stats["is_buildup"]:
        return "buildup"
    if stats["has_silence"] and stats["mean_energy"] < 0.35:
        return "reflection"
    return "tension" if start_s < duration_s * 0.5 else "release"


def infer_cuts_and_arc(measured: dict, transcript: dict, settings: Settings, muse_max_s: float | None = None) -> tuple[dict, dict]:
    """Generate clearly labeled inferred cut candidates, scene windows, and emotional_arc.json draft from measured audio."""
    duration_s = float(measured["duration_s"])
    af = settings["audio_first"]
    min_len = float(af["preferred_scene_min_s"])
    max_len = float(af["preferred_scene_max_s"])
    if muse_max_s is not None and muse_max_s > 0:
        max_len = min(max_len, float(muse_max_s))
    min_len = min(min_len, max_len * 0.75, max(1.0, duration_s / 2))

    beat_times = measured.get("beat_times_s", [])
    anchors: list[tuple[float, str]] = []
    for s in measured.get("silences", []):
        mid = round((s["start_s"] + s["end_s"]) / 2, 3)
        anchors.append((mid, "silence_midpoint"))
    for seg in transcript.get("segments", []):
        anchors.append((float(seg["end_s"]), "speech_phrase_end"))
    for c in measured["energy_summary"].get("climax_windows", []):
        anchors.append((float(c["start_s"]), "climax_onset"))
    for d in measured["energy_summary"].get("energy_drops", []):
        anchors.append((float(d["time_s"]), "energy_drop"))

    # Filter anchors into clean contiguous boundaries inside (0, duration_s)
    anchors.sort(key=lambda item: item[0])
    cuts: list[dict] = []
    last_t = 0.0
    for t, reason in anchors:
        snapped = _nearest_beat(t, beat_times)
        if snapped - last_t >= min_len and duration_s - snapped >= min_len:
            if not cuts or snapped - cuts[-1]["time_s"] >= min_len:
                cuts.append({"time_s": round(snapped, 3), "reason": reason})
                last_t = snapped

    # Subdivide any span exceeding max_len so scenes respect Muse clip capabilities
    boundaries = [0.0, *(c["time_s"] for c in cuts), duration_s]
    reasons = {c["time_s"]: c["reason"] for c in cuts}
    refined: list[float] = [0.0]
    for idx in range(len(boundaries) - 1):
        a, b = boundaries[idx], boundaries[idx + 1]
        span = b - a
        if span > max_len + 0.05:
            parts = max(2, math.ceil(span / max_len))
            step = span / parts
            for k in range(1, parts):
                cand = round(_nearest_beat(a + k * step, beat_times), 3)
                if cand - refined[-1] >= 1.0 and b - cand >= 1.0:
                    refined.append(cand)
                    reasons.setdefault(cand, "max_scene_duration_split")
        if b not in refined:
            refined.append(round(b, 3))

    energy_curve = measured.get("energy_curve", [])
    silences = measured.get("silences", [])
    climaxes = measured["energy_summary"].get("climax_windows", [])
    buildups = measured["energy_summary"].get("buildup_windows", [])
    segments = transcript.get("segments", [])

    suggested_windows: list[dict] = []
    arc_segments: list[dict] = []
    for idx in range(len(refined) - 1):
        start_s, end_s = refined[idx], refined[idx + 1]
        dur_s = round(end_s - start_s, 3)
        win_rows = [w for w in energy_curve if w["end_s"] > start_s and w["start_s"] < end_s]
        mean_e = round(sum(w["intensity"] for w in win_rows) / len(win_rows), 4) if win_rows else 0.0
        peak_e = round(max((w["intensity"] for w in win_rows), default=0.0), 4)
        has_silence = any(s["end_s"] > start_s and s["start_s"] < end_s for s in silences)
        is_climax = any(c["end_s"] > start_s and c["start_s"] < end_s for c in climaxes) or peak_e >= 0.82
        is_buildup = any(b["end_s"] > start_s and b["start_s"] < end_s for b in buildups)
        matched_text = " ".join(
            seg["text"] for seg in segments if seg["end_s"] > start_s + 0.05 and seg["start_s"] < end_s - 0.05
        ).strip()
        stats = {
            "mean_energy": mean_e,
            "peak_energy": peak_e,
            "has_silence": has_silence,
            "is_climax": is_climax,
            "is_buildup": is_buildup,
        }
        phase = _phase_for_window(start_s, end_s, duration_s, stats)
        suggested_windows.append({
            "scene_id": f"scene_{idx + 1:02d}",
            "start_s": start_s,
            "end_s": end_s,
            "duration_s": dur_s,
            "cut_reason_in": reasons.get(start_s, "opening" if idx == 0 else "measured_anchor"),
            "phase_inferred": phase,
            "mean_energy": mean_e,
            "peak_energy": peak_e,
            "transcript_slice": matched_text,
        })
        arc_segments.append({
            "arc_id": f"arc_{idx + 1:02d}",
            "start_s": start_s,
            "end_s": end_s,
            "phase_inferred": phase,
            "measured_signals": stats,
            "inferred_interpretation": {
                "emotion": "climax_empowerment" if is_climax else "rising_hope" if is_buildup else "quiet_introspection",
                "narrative_role": f"Inferred {phase} beat synced to [{start_s:.2f}s–{end_s:.2f}s]; refine in Stage 2.",
                "key_lines": [matched_text] if (matched_text and (is_climax or idx == 0)) else [],
                "visual_pacing_note": (
                    "Hold emotional focus; subtle push-in or stillness." if peak_e < 0.4
                    else "Strong emotional focal point; match intensity." if is_climax
                    else "Steady contemplative pacing."
                ),
            },
        })

    inferred = {
        "disclaimer": (
            "All fields under 'inferred' are interpretive/editorial suggestions derived from measured signals; "
            "refine emotional meaning and scene storytelling in Stage 2."
        ),
        "candidate_cut_points": [{"time_s": t, "reason": reasons.get(t, "split")} for t in refined[1:-1]],
        "suggested_scene_windows": suggested_windows,
        "key_lines": [s["text"] for s in segments if any(
            c["end_s"] > s["start_s"] and c["start_s"] < s["end_s"] for c in climaxes
        )] or ([segments[0]["text"]] if segments else []),
        "notes": [
            f"Tempo/BPM: {measured['tempo_bpm']} ({measured['tempo_status']})"
            if measured["tempo_bpm"] is not None
            else f"Tempo/BPM not measured ({measured['tempo_status']}).",
            f"Transcript status: {transcript['status']} ({transcript['timing_granularity']} timing).",
        ],
    }
    emotional_arc = {
        "schema_version": 1,
        "production_mode": "audio_first",
        "duration_s": duration_s,
        "measured_summary": {
            "acoustic_backend": measured["acoustic_backend"],
            "tempo_bpm": measured["tempo_bpm"],
            "tempo_status": measured["tempo_status"],
            "silence_count": len(silences),
            "climax_windows": climaxes,
            "buildup_windows": buildups,
        },
        "segments": arc_segments,
    }
    return inferred, emotional_arc


def _init_or_update_state(
    paths: EpisodePaths,
    *,
    review_mode: str,
    transcript_status: str,
    warnings: list[str],
) -> None:
    state_path = paths.working("production_state.json")
    existing = read_json(state_path) if state_path.is_file() else {}
    revision = int(existing.get("script_revision", 1)) if isinstance(existing, dict) else 1
    next_status = (
        "awaiting_audio_analysis"
        if transcript_status in {"unavailable", "supplied_text_untimed"}
        else "awaiting_storyboard_approval"
        if review_mode == "quality"
        else "awaiting_prompt_approval"
    )
    blockers = [w for w in warnings if w]
    blockers.append(
        "Original sound commercial/TikTok usage rights are unverified; confirm before publishing."
    )
    state = {
        "schema_version": 1,
        "production_mode": "audio_first",
        "book_slug": paths.book,
        "episode_id": paths.episode,
        "mode": review_mode,
        "status": next_status,
        "script_revision": revision,
        "approved_script_revision": existing.get("approved_script_revision") if isinstance(existing, dict) else None,
        "approved_prompt_revision": existing.get("approved_prompt_revision") if isinstance(existing, dict) else None,
        "expected_clips": existing.get("expected_clips", []) if isinstance(existing, dict) else [],
        "received_clips": existing.get("received_clips", []) if isinstance(existing, dict) else [],
        "blockers": blockers,
        "updated_at": _now(),
        "final_path": existing.get("final_path") if isinstance(existing, dict) else None,
        "engine": existing.get("engine", {}) if isinstance(existing, dict) else {},
    }
    write_json(state_path, state)


def analyze_audio(
    paths: EpisodePaths,
    audio_input: Path,
    settings: Settings,
    media: Media,
    *,
    transcript_path: Path | None = None,
    backend: str = "auto",
    whisper_model: str | None = None,
    language: str | None = None,
    muse_max_s: float | None = None,
    review_mode: str = "quality",
) -> dict:
    """Run Stage 1 Audio Intelligence and write audio_analysis.json, emotional_arc.json, and optional transcript.srt."""
    paths.directory.mkdir(parents=True, exist_ok=True)
    paths.audio.mkdir(parents=True, exist_ok=True)
    paths.clips.mkdir(parents=True, exist_ok=True)

    source = import_source_audio(paths, audio_input)
    source_hash = sha256(source)
    model_size = whisper_model or settings["audio_first"]["whisper_model"]

    with TemporaryDirectory(prefix=".analyze-", dir=paths.audio) as tmp:
        pcm_wav = Path(tmp) / "analysis_16k.wav"
        measured = measure_acoustic_profile(media, source, settings, pcm_wav=pcm_wav)
        transcript = transcribe_audio(
            pcm_wav,
            measured["duration_s"],
            backend=backend,
            model_size=model_size,
            language=language,
            transcript_path=transcript_path,
        )

    inferred, emotional_arc = infer_cuts_and_arc(measured, transcript, settings, muse_max_s=muse_max_s)

    warnings: list[str] = []
    if transcript.get("warning"):
        warnings.append(transcript["warning"])
    af = settings["audio_first"]
    if not af["min_duration_s"] <= measured["duration_s"] <= af["max_duration_s"]:
        warnings.append(
            f"Measured audio duration {measured['duration_s']:.2f}s is outside configured "
            f"[{af['min_duration_s']}, {af['max_duration_s']}]s range."
        )

    srt_path = paths.working("transcript.srt")
    has_timed_transcript = bool(transcript["segments"])
    if has_timed_transcript:
        write_transcript_srt(srt_path, transcript["segments"])
    elif srt_path.is_file():
        srt_path.unlink()

    analysis = {
        "schema_version": 1,
        "production_mode": "audio_first",
        "analyzed_at": _now(),
        "source_audio": {
            "path": relative(paths.root, source),
            "sha256": source_hash,
            "duration_s": measured["duration_s"],
            "sample_rate": measured["sample_rate"],
            "channels": measured["channels"],
            "codec": measured["codec"],
            "format": measured["format"],
            "rights_status": "unverified_requires_user_check",
        },
        "measured": {
            "duration_s": measured["duration_s"],
            "loudness": measured["loudness"],
            "silences": measured["silences"],
            "energy_window_s": measured["energy_window_s"],
            "energy_summary": measured["energy_summary"],
            "energy_curve": measured["energy_curve"],
            "acoustic_backend": measured["acoustic_backend"],
            "tempo_bpm": measured["tempo_bpm"],
            "tempo_status": measured["tempo_status"],
            "beat_times_s": measured["beat_times_s"],
            "onset_times_s": measured["onset_times_s"],
            "spectral_centroid_mean_hz": measured["spectral_centroid_mean_hz"],
            "transcript": {k: v for k, v in transcript.items() if k != "warning"},
        },
        "inferred": inferred,
        "warnings": warnings,
    }
    write_json(paths.working("audio_analysis.json"), analysis)
    write_json(paths.working("emotional_arc.json"), emotional_arc)
    _init_or_update_state(
        paths,
        review_mode=review_mode,
        transcript_status=transcript["status"],
        warnings=warnings,
    )
    return analysis


def prepare_master_audio(paths: EpisodePaths, data: EpisodeData, settings: Settings, media: Media) -> dict:
    """Prepare untouched master_audio.wav and master_timings.json from the MODE B source sound."""
    source_meta = data.script.get("source_audio", {})
    source_rel = source_meta.get("path")
    if not source_rel:
        raise PipelineError("scene_plan.json is missing source_audio.path")
    source = resolve_repo(paths.root, source_rel)
    if not source.is_file():
        raise PipelineError(f"Missing MODE B source audio: {source_rel}")
    expected_sha = source_meta.get("sha256")
    actual_sha = sha256(source)
    if expected_sha and expected_sha != actual_sha:
        raise PipelineError("Source audio SHA-256 changed after Stage 1 analysis. Re-run analyze-audio or update scene_plan.json.")

    probe = media.probe(source)
    audio = probe.get("audio")
    if not audio or not (audio.get("duration_s") or probe.get("duration_s")):
        raise PipelineError(f"Unusable MODE B source audio stream: {source_rel}")
    media.decode(source, video=False)

    rate = settings["audio"]["sample_rate"]
    paths.audio.mkdir(parents=True, exist_ok=True)
    master_wav = paths.audio / "master_audio.wav"
    with temporary_output(master_wav) as temp:
        media.ffmpeg([
            "-v", "error", "-xerror", "-y", "-i", source,
            "-map", "0:a:0", "-vn", "-ac", "2", "-ar", str(rate), "-c:a", "pcm_s24le", temp,
        ])
    measured_probe = media.probe(master_wav)
    duration_s = float((measured_probe.get("audio") or {}).get("duration_s") or measured_probe.get("duration_s") or 0)
    if duration_s <= 0:
        raise PipelineError("Failed to prepare master_audio.wav")

    scenes = data.scenes
    last_end = float(scenes[-1]["end_s"])
    if abs(duration_s - last_end) > 0.15:
        raise PipelineError(
            f"scene_plan.json ends at {last_end:.3f}s, which differs from measured master audio ({duration_s:.3f}s)."
        )

    # Load transcript cues from transcript.srt (user-editable) or audio_analysis.json
    transcript_cues: list[dict] = []
    analysis_path = paths.working("audio_analysis.json")
    analysis_segments: list[dict] = []
    if analysis_path.is_file():
        analysis = read_json(analysis_path)
        analysis_segments = analysis.get("measured", {}).get("transcript", {}).get("segments", []) or []

    srt_path = paths.working("transcript.srt")
    if srt_path.is_file() and srt_path.stat().st_size > 0:
        parsed_srt = parse_srt(srt_path, duration_s)
        for idx, cue in enumerate(parsed_srt):
            bounds = []
            if idx < len(analysis_segments) and analysis_segments[idx].get("text", "").strip() == cue["text"]:
                for w in analysis_segments[idx].get("words", []):
                    bounds.append({
                        "type": "WordBoundary",
                        "text": w["word"],
                        "start_s": max(cue["start_s"], float(w["start_s"])),
                        "end_s": min(cue["end_s"], float(w["end_s"])),
                    })
            transcript_cues.append({
                "start_s": cue["start_s"],
                "end_s": cue["end_s"],
                "text": cue["text"],
                "boundaries": bounds,
            })
    elif analysis_segments:
        for seg in analysis_segments:
            text = str(seg.get("text", "")).strip()
            if not text:
                continue
            start_s = max(0.0, float(seg["start_s"]))
            end_s = min(duration_s, float(seg["end_s"]))
            if end_s <= start_s:
                continue
            bounds = [
                {
                    "type": "WordBoundary",
                    "text": w["word"],
                    "start_s": max(start_s, float(w["start_s"])),
                    "end_s": min(end_s, float(w["end_s"])),
                }
                for w in seg.get("words", [])
                if w.get("word") and float(w["end_s"]) > float(w["start_s"])
            ]
            transcript_cues.append({"start_s": start_s, "end_s": end_s, "text": text, "boundaries": bounds})

    scene_timings: list[dict] = []
    cursor = 0.0
    for idx, scene in enumerate(scenes):
        start_s = cursor
        end_s = duration_s if idx == len(scenes) - 1 else min(duration_s, float(scene["end_s"]))
        text = scene.get("narration", "")
        is_speech = bool(scene.get("audio_segment", {}).get("is_speech")) and bool(text.strip())
        scene_timings.append({
            "scene_id": scene["scene_id"],
            "text": text,
            "start_s": round(start_s, 6),
            "end_s": round(end_s, 6),
            "speech_start_s": round(start_s, 6) if is_speech else None,
            "speech_end_s": round(end_s, 6) if is_speech else None,
            "boundaries": [],
        })
        cursor = end_s

    warnings: list[str] = []
    if not transcript_cues:
        warnings.append("No timed transcript cues found; video will render without burned-in speech captions.")

    timings_payload = {
        "schema_version": 1,
        "production_mode": "audio_first",
        "script_revision": data.script["script_revision"],
        "source_path": source_rel,
        "source_sha256": actual_sha,
        "duration_s": duration_s,
        "time_unit": "seconds",
        "scenes": scene_timings,
        "transcript_cues": transcript_cues,
        "warnings": warnings,
    }
    write_json(paths.audio / "master_timings.json", timings_payload)
    return timings_payload
