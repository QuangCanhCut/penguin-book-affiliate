"""Prepare time-aligned audio stems and master them with FFmpeg."""

from __future__ import annotations

import json
import math
import re
from pathlib import Path
from tempfile import TemporaryDirectory

from .config import Settings
from .io_utils import PipelineError, temporary_output, write_json
from .media_utils import Media
from .paths import EpisodePaths, relative, resolve_repo


def _format_audio(rate: int) -> str:
    return f"aresample={rate},aformat=sample_fmts=fltp:channel_layouts=stereo"


def _stem_duration(samples: int) -> str:
    return f"apad=whole_len={samples},atrim=end_sample={samples},asetpts=PTS-STARTPTS"


def _write_stem(media: Media, path: Path, rate: int, samples: int, inputs: list, graph: str,
                codec: str = "pcm_f32le") -> None:
    with temporary_output(path) as temp:
        media.ffmpeg([
            "-y", "-xerror", *inputs, "-filter_complex_threads", "1", "-filter_complex", graph,
            "-map", "[out]", "-ar", str(rate), "-ac", "2", "-c:a", codec, temp,
        ])
        probe = media.probe(temp)
        if not probe["audio"] or abs(probe["duration_s"] - samples / rate) > 0.006:
            raise PipelineError(f"Audio stem has incorrect duration: {path.name}")


def _event_filters(label: str, event: dict, source_duration: float, rate: int,
                   canvas_samples: int, fade_s: float) -> list[str]:
    """Return a single event graph, padded and positioned on the timeline."""
    offset = round(event["source_in_s"] * rate)
    source_samples = round(source_duration * rate) - offset
    start = round(event["start_s"] * rate)
    length = min(canvas_samples, round(event["end_s"] * rate)) - start
    speed = event.get("speed", 1.0)
    if source_samples <= 0 or length <= 0:
        raise PipelineError(f"Audio event has no playable samples: {event['path']}")
    parts = [
        f"[{label}:a:0]{_format_audio(rate)},atrim=start_sample={offset},"
        f"asetpts=PTS-STARTPTS[a{label}]"
    ]
    source = f"[a{label}]"
    played = min(length, round(source_samples / speed))
    if event.get("loop") and played < length:
        # A cycle begins just after the head crossfade and ends at the same point in the head.
        # The two ends meet without a hard splice when aloop repeats the cycle.
        blend = min(round(0.08 * rate), source_samples // 4)
        if blend < 1:
            raise PipelineError(f"Audio is too short to loop: {event['path']}")
        tail = source_samples - blend
        parts.extend([
            f"{source}asplit=4[h{label}][b{label}][t{label}][i{label}]",
            f"[h{label}]atrim=end_sample={blend},asetpts=PTS-STARTPTS[head{label}]",
            f"[i{label}]atrim=end_sample={blend},asetpts=PTS-STARTPTS[intro{label}]",
            f"[t{label}]atrim=start_sample={tail},asetpts=PTS-STARTPTS[tail{label}]",
            f"[b{label}]atrim=start_sample={blend}:end_sample={tail},asetpts=PTS-STARTPTS[body{label}]",
            f"[tail{label}][head{label}]acrossfade=ns={blend}:c1=tri:c2=tri[seam{label}]",
            f"[body{label}][seam{label}]concat=n=2:v=0:a=1,"
            f"aloop=loop=-1:size={tail}[cycle{label}]",
            f"[intro{label}][cycle{label}]concat=n=2:v=0:a=1[loop{label}]",
        ])
        source = f"[loop{label}]"
        played = length
    fade = min(round(fade_s * rate), max(0, played // 2))
    filters = []
    if speed != 1:
        filters.append(f"atempo={speed:.8f}")
    filters.extend([f"atrim=end_sample={length}", f"volume={event['gain']:.8f}"])
    if fade:
        filters.extend([
            f"afade=t=in:ss=0:ns={fade}",
            f"afade=t=out:ss={played - fade}:ns={fade}",
        ])
    filters.extend([f"adelay={start}S:all=1", _stem_duration(canvas_samples)])
    parts.append(f"{source}{','.join(filters)}[event{label}]")
    return parts


def _probe_audio(media: Media, path: Path) -> float:
    info = media.probe(path)
    stream = info["audio"]
    duration = (stream.get("duration_s") or info["duration_s"]) if stream else 0
    if not duration:
        raise PipelineError(f"No usable audio stream: {path}")
    return duration


def _prepared_events(paths: EpisodePaths, timeline: dict, media: Media,
                     warnings: list[str]) -> dict[str, list[tuple[Path, dict, float]]]:
    groups: dict[str, list[tuple[Path, dict, float]]] = {"ambience": [], "sfx": []}
    durations = {}
    for event in timeline["audio_events"]:
        kind = event["kind"]
        folder = paths.directory / "clips" if kind == "source" else paths.root / "assets" / "sfx"
        path = resolve_repo(paths.root, event["path"], within=folder)
        if path not in durations:
            try:
                durations[path] = _probe_audio(media, path)
                media.decode(path, video=False)
            except (OSError, PipelineError) as exc:
                durations[path] = None
                warnings.append(f"Optional audio omitted ({event['path']}): {exc}")
        duration = durations[path]
        if duration is None:
            continue
        if event["source_in_s"] >= duration:
            warnings.append(f"Optional audio omitted because source offset exceeds duration: {event['path']}")
            continue
        groups["sfx" if kind == "sfx" else "ambience"].append((path, event, duration))
    return groups


def _mix_events(media: Media, scratch: Path, output: Path, events: list[tuple[Path, dict, float]],
                rate: int, samples: int) -> None:
    if not events:
        _silence(media, output, rate, samples)
        return
    # Bound each graph and its Windows command line independently of the number of events.
    batches = []
    for index in range(0, len(events), 8):
        inputs = []
        graph = []
        labels = []
        for number, (source, event, duration) in enumerate(events[index:index + 8]):
            inputs.extend(["-i", source])
            graph.extend(_event_filters(str(number), event, duration, rate, samples, 0.025))
            labels.append(f"[event{number}]")
        graph.append(f"{''.join(labels)}amix=inputs={len(labels)}:normalize=0[out]")
        batch = output if len(events) <= 8 else scratch / f"{output.stem}-{index}.wav"
        _write_stem(media, batch, rate, samples, inputs, ";".join(graph))
        batches.append(batch)
    if len(batches) > 1:
        inputs = [arg for source in batches for arg in ("-i", source)]
        labels = "".join(f"[{i}:a:0]" for i in range(len(batches)))
        _write_stem(media, output, rate, samples, inputs,
                    f"{labels}amix=inputs={len(batches)}:normalize=0[out]")


def _silence(media: Media, path: Path, rate: int, samples: int) -> None:
    _write_stem(media, path, rate, samples, ["-f", "lavfi", "-i", f"anullsrc=r={rate}:cl=stereo"],
                f"[0:a:0]{_stem_duration(samples)}[out]")


def _mix_music(paths: EpisodePaths, timeline: dict, settings: Settings, media: Media,
               voice: Path, voice_gain_db: float, voice_loudness: float, output: Path,
               rate: int, samples: int, warnings: list[str]) -> bool:
    music = timeline["music"]
    if music is None:
        _silence(media, output, rate, samples)
        return False
    source = resolve_repo(paths.root, music["path"], within=paths.root / "assets" / "music")
    try:
        duration = _probe_audio(media, source)
        media.decode(source, video=False)
    except (OSError, PipelineError) as exc:
        warnings.append(f"Optional music omitted ({music['path']}): {exc}")
        _silence(media, output, rate, samples)
        return False
    event = {**music, "source_in_s": music["offset_s"], "loop": True}
    graph = _event_filters("0", event, duration, rate, samples, settings["audio"]["music_fade_s"])
    inputs = ["-i", source]
    audio = settings["audio"]
    ducking = audio["ducking"]
    speech_gain = audio["speech_music_gain"] / audio["music_gain"] if audio["music_gain"] else 1
    ducked = music["ducking"] and speech_gain < 1 and ducking["ratio"] > 1 and music["gain"] > 0
    if ducked:
        # Calibrate the RMS sidechain against the measured narration level. Speech peaks and
        # quiet phrases still receive different attenuation through the compressor envelope.
        threshold = max(0.000976563, ducking["threshold"])
        voice_rms = 10 ** ((voice_loudness + voice_gain_db - 3) / 20)
        slope = 1 - 1 / ducking["ratio"]
        log_level = math.log(threshold / voice_rms) - math.log(max(speech_gain, 0.001)) / slope
        level = math.exp(max(math.log(0.015625), min(math.log(64), log_level)))
        graph.extend([
            "[event0]asetnsamples=n=1024:p=0[music_sc]",
            f"[1:a:0]{_format_audio(rate)},volume={voice_gain_db:.3f}dB,{_stem_duration(samples)},asetnsamples=n=1024:p=0[sidechain]",
            f"[music_sc][sidechain]sidechaincompress=threshold={threshold}:knee=1:"
            f"ratio={ducking['ratio']}:attack={ducking['attack_ms']}:"
            f"release={ducking['release_ms']}:level_sc={level:.8f},{_stem_duration(samples)}[out]",
        ])
        inputs.extend(["-i", voice])
    else:
        graph.append("[event0]anull[out]")
    _write_stem(media, output, rate, samples, inputs, ";".join(graph))
    return ducked


def _measure(media: Media, path: Path, loudness: float, peak: float) -> dict[str, str]:
    result = media.ffmpeg([
        "-loglevel", "info", "-xerror", "-i", path, "-vn", "-af",
        f"loudnorm=I={loudness}:TP={peak}:LRA=9:print_format=json", "-f", "null", "-",
    ])
    matches = re.findall(r'\{\s*"input_i".*?\}', result.stderr, re.DOTALL)
    if not matches:
        raise PipelineError(f"FFmpeg did not return loudness measurements for {path.name}")
    return json.loads(matches[-1])


def _number(value: str) -> float | None:
    number = float(value)
    return number if math.isfinite(number) else None


def _master(media: Media, premaster: Path, output: Path, settings: Settings,
            rate: int, samples: int) -> tuple[dict, dict]:
    loudness = settings["audio"]["loudness_lufs"]
    peak = settings["audio"]["true_peak_db"]
    measured = _measure(media, premaster, loudness, peak)
    if _number(measured["input_i"]) is None:
        raise PipelineError("Narration mix has no measurable loudness. Check voiceover.wav.")
    apply_measurements = {
        "measured_I": "input_i", "measured_TP": "input_tp", "measured_LRA": "input_lra",
        "measured_thresh": "input_thresh", "offset": "target_offset",
    }
    normalization = f"loudnorm=I={loudness}:TP={peak}:LRA=9"
    if all(_number(measured[key]) is not None for key in apply_measurements.values()):
        normalization += ":linear=true" + "".join(
            f":{option}={measured[key]}" for option, key in apply_measurements.items()
        )
    # Keep the outer temporary file until the mastered audio can be remeasured.
    with temporary_output(output) as temp:
        graph = f"[0:a:0]{normalization},aresample={rate},{_stem_duration(samples)}[out]"
        _write_stem(media, temp, rate, samples, ["-i", premaster], graph, codec="pcm_s24le")
        mastered = _measure(media, temp, loudness, peak)
        true_peak = _number(mastered["input_tp"])
        if true_peak is None or true_peak >= 0:
            raise PipelineError("Mastered audio is silent or clips. Check the mix and true-peak target.")
    return measured, mastered


def mix_audio(paths: EpisodePaths, timeline: dict, settings: Settings, media: Media) -> dict:
    """Mix only explicitly selected tracks and verify the mastered output."""
    rate = settings["audio"]["sample_rate"]
    samples = round(timeline["duration_s"] * rate)
    voice = paths.audio / "voiceover.wav"
    paths.audio.mkdir(parents=True, exist_ok=True)
    duration = _probe_audio(media, voice)
    tolerance = 1 / timeline["fps"] + 0.005
    if abs(duration - samples / rate) > tolerance:
        raise PipelineError("Voiceover length differs from the timeline. Rebuild voiceover and timeline.")
    warnings: list[str] = []
    target = settings["audio"]["loudness_lufs"]
    peak = settings["audio"]["true_peak_db"]
    voice_loudness = _number(_measure(media, voice, target, peak)["input_i"])
    if voice_loudness is None:
        raise PipelineError("Voiceover has no measurable speech-level audio. Check voiceover.wav.")
    gain_needed = target - 2 - voice_loudness
    voice_gain_db = min(18, gain_needed)
    if gain_needed > voice_gain_db:
        warnings.append("Voiceover is unusually quiet. Review intelligibility or import a clearer recording.")
    music = paths.audio / "music_mix.wav"
    ambience = paths.audio / "ambience_mix.wav"
    sfx = paths.audio / "sfx_mix.wav"
    final = paths.audio / "final_audio.wav"
    groups = _prepared_events(paths, timeline, media, warnings)
    with TemporaryDirectory(prefix="mix-", dir=paths.audio) as work:
        scratch = Path(work)
        ducked = _mix_music(paths, timeline, settings, media, voice, voice_gain_db, voice_loudness,
                            music, rate, samples, warnings)
        _mix_events(media, scratch, ambience, groups["ambience"], rate, samples)
        _mix_events(media, scratch, sfx, groups["sfx"], rate, samples)
        premaster = scratch / "premaster.wav"
        graph = (
            f"[0:a:0]{_format_audio(rate)},volume={voice_gain_db:.3f}dB,{_stem_duration(samples)}[voice];"
            "[voice][1:a:0][2:a:0][3:a:0]amix=inputs=4:normalize=0[out]"
        )
        # Float premaster avoids clamping a transient before loudness normalization.
        media.ffmpeg([
            "-xerror", "-i", voice, "-i", music, "-i", ambience, "-i", sfx,
            "-filter_complex_threads", "1", "-filter_complex", graph, "-map", "[out]",
            "-c:a", "pcm_f32le", premaster,
        ])
        before, after = _master(media, premaster, final, settings, rate, samples)
    actual_loudness = _number(after["input_i"])
    if actual_loudness is None or abs(actual_loudness - target) > 2:
        warnings.append("Measured loudness differs from the target by more than 2 LUFS; listen before approval.")
    true_peak = _number(after["input_tp"])
    if true_peak is not None and true_peak > peak + 0.2:
        warnings.append("Measured true peak exceeds the configured target; review the mix before approval.")
    report = {
        "sample_rate": rate,
        "channels": 2,
        "duration_s": samples / rate,
        "track_paths": {path.stem: relative(paths.root, path) for path in (voice, music, ambience, sfx, final)},
        "ducking_applied": ducked,
        "music_gain": timeline["music"]["gain"] if timeline["music"] else None,
        "configured_music_gain": settings["audio"]["music_gain"],
        "configured_speech_music_gain": settings["audio"]["speech_music_gain"],
        "ambience_events": len(groups["ambience"]),
        "sfx_events": len(groups["sfx"]),
        "narration_lufs": voice_loudness,
        "narration_gain_db": voice_gain_db,
        "premaster_lufs": _number(before["input_i"]),
        "integrated_lufs": actual_loudness,
        "true_peak_dbtp": true_peak,
        "loudness_range_lu": _number(after["input_lra"]),
        "listening_review": "REVIEW_REQUIRED",
        "warnings": warnings,
    }
    write_json(paths.audio / "audio_report.json", report)
    return report


def mix_audio_master(paths: EpisodePaths, timeline: dict, settings: Settings, media: Media) -> dict:
    """Preserve MODE B master sound as timeline clock, mute Muse clips, and optionally layer approved SFX."""
    rate = settings["audio"]["sample_rate"]
    samples = round(timeline["duration_s"] * rate)
    master = paths.audio / "master_audio.wav"
    paths.audio.mkdir(parents=True, exist_ok=True)
    duration = _probe_audio(media, master)
    tolerance = 1 / timeline["fps"] + 0.005
    if abs(duration - samples / rate) > tolerance:
        raise PipelineError("Master audio length differs from edit_timeline. Re-run prepare-audio and timeline.")

    warnings: list[str] = []
    target = settings["audio"]["loudness_lufs"]
    peak_target = settings["audio_first"]["master_true_peak_db"]
    normalize_master = settings["audio_first"]["normalize_master"]

    music = paths.audio / "music_mix.wav"
    ambience = paths.audio / "ambience_mix.wav"
    sfx = paths.audio / "sfx_mix.wav"
    final = paths.audio / "final_audio.wav"
    groups = _prepared_events(paths, timeline, media, warnings)
    has_extra_layers = bool(groups["ambience"] or groups["sfx"])

    with TemporaryDirectory(prefix="mix-master-", dir=paths.audio) as work:
        scratch = Path(work)
        _silence(media, music, rate, samples)
        _mix_events(media, scratch, ambience, groups["ambience"], rate, samples)
        _mix_events(media, scratch, sfx, groups["sfx"], rate, samples)

        if not has_extra_layers and not normalize_master:
            with temporary_output(final) as temp:
                graph = f"[0:a:0]{_format_audio(rate)},{_stem_duration(samples)}[out]"
                _write_stem(media, temp, rate, samples, ["-i", master], graph, codec="pcm_s24le")
                after = _measure(media, temp, target, peak_target)
                tp = _number(after["input_tp"])
                if tp is None or tp >= 0.0:
                    warnings.append(
                        f"Source audio true peak was {tp} dBTP (>= 0); applied gentle peak limiter to prevent clipping."
                    )
                    limit_lin = 10 ** (peak_target / 20)
                    lim_graph = (
                        f"[0:a:0]{_format_audio(rate)},alimiter=limit={limit_lin:.6f}:attack=5:release=50,"
                        f"{_stem_duration(samples)}[out]"
                    )
                    _write_stem(media, temp, rate, samples, ["-i", master], lim_graph, codec="pcm_s24le")
                    after = _measure(media, temp, target, peak_target)
            before = after
        else:
            premaster = scratch / "premaster.wav"
            graph = (
                f"[0:a:0]{_format_audio(rate)},{_stem_duration(samples)}[master];"
                "[master][1:a:0][2:a:0]amix=inputs=3:normalize=0[out]"
            )
            media.ffmpeg([
                "-xerror", "-i", master, "-i", ambience, "-i", sfx,
                "-filter_complex_threads", "1", "-filter_complex", graph, "-map", "[out]",
                "-c:a", "pcm_f32le", premaster,
            ])
            master_settings = {**settings, "audio": {**settings["audio"], "true_peak_db": peak_target}}
            before, after = _master(media, premaster, final, master_settings, rate, samples)

    report = {
        "production_mode": "audio_first",
        "master_audio_preserved": True,
        "muse_audio_muted": True,
        "sample_rate": rate,
        "channels": 2,
        "duration_s": samples / rate,
        "track_paths": {path.stem: relative(paths.root, path) for path in (master, music, ambience, sfx, final)},
        "ducking_applied": False,
        "ambience_events": len(groups["ambience"]),
        "sfx_events": len(groups["sfx"]),
        "premaster_lufs": _number(before["input_i"]),
        "integrated_lufs": _number(after["input_i"]),
        "true_peak_dbtp": _number(after["input_tp"]),
        "loudness_range_lu": _number(after["input_lra"]),
        "listening_review": "REVIEW_REQUIRED",
        "rights_reminder": "Verify TikTok/commercial usage rights for the original sound before publishing.",
        "warnings": warnings,
    }
    write_json(paths.audio / "audio_report.json", report)
    return report
