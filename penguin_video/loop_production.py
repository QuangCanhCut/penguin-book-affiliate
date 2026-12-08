"""Loop/trim video + master audio + single-word dynamic caption production workflow."""

from __future__ import annotations

import importlib.util
import math
import os
import re
import shutil
import wave
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from .audio_analysis import _measure_loudness, _measure_silences
from .config import Settings, load_settings
from .io_utils import PipelineError, read_json, sha256, temporary_output, write_json, write_text
from .media_utils import Media
from .paths import relative
from .render import _clock, _resize
from .single_word_captions import (
    build_single_word_ass,
    normalize_word_timestamps,
    verify_single_word_exclusivity,
    write_single_word_ass,
)
from .subtitles import _supports_vietnamese, find_font
from PIL import ImageFont


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def extract_vocal_copy(media: Media, source_audio: Path, output_wav: Path) -> None:
    """Create a 16 kHz mono vocal-focused copy for ASR only (never used in final render)."""
    media.ffmpeg([
        "-v", "error", "-xerror", "-y", "-i", source_audio,
        "-map", "0:a:0", "-vn",
        "-af", "highpass=f=95,lowpass=f=7600,acompressor=threshold=-22dB:ratio=2.5:attack=15:release=120",
        "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", output_wav,
    ])


def _extract_plain_16k(media: Media, source_audio: Path, output_wav: Path) -> None:
    media.ffmpeg([
        "-v", "error", "-xerror", "-y", "-i", source_audio,
        "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", output_wav,
    ])


def transcribe_word_level(
    media: Media,
    source_audio: Path,
    duration_s: float,
    scratch: Path,
    *,
    model_size: str = "medium",
    language: str | None = None,
) -> dict:
    """Transcribe source audio with genuine word-level timestamps via local faster-whisper."""
    if importlib.util.find_spec("faster_whisper") is None:
        raise PipelineError("faster-whisper is required for word-level alignment. Install it in .venv.")
    from faster_whisper import WhisperModel

    raw_16k = scratch / "asr_raw_16k.wav"
    vocal_16k = scratch / "asr_vocal_16k.wav"
    _extract_plain_16k(media, source_audio, raw_16k)
    extract_vocal_copy(media, source_audio, vocal_16k)

    model = WhisperModel(
        model_size,
        device="cpu",
        compute_type="int8",
        local_files_only=os.environ.get("HF_HUB_OFFLINE") in {"1", "true", "True"},
    )

    def _load_wav_f32(wav_path: Path):
        import numpy as np
        with wave.open(str(wav_path), "rb") as wf:
            raw = wf.readframes(wf.getnframes())
        return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0

    def _run(wav_path: Path) -> dict:
        audio_arr = _load_wav_f32(wav_path)
        segments_iter, info = model.transcribe(
            audio_arr,
            language=language,
            word_timestamps=True,
            vad_filter=True,
            condition_on_previous_text=True,
        )
        segments, words = [], []
        for seg in segments_iter:
            text = (seg.text or "").strip()
            if not text:
                continue
            seg_words = []
            for w in getattr(seg, "words", None) or []:
                wt = (w.word or "").strip()
                if wt and float(w.end) > float(w.start):
                    item = {
                        "word": wt,
                        "start_s": round(max(0.0, float(w.start)), 3),
                        "end_s": round(min(duration_s, float(w.end)), 3),
                        "probability": round(float(getattr(w, "probability", 0.0)), 4),
                    }
                    seg_words.append(item)
                    words.append(item)
            segments.append({
                "start_s": round(max(0.0, float(seg.start)), 3),
                "end_s": round(min(duration_s, float(seg.end)), 3),
                "text": text,
                "words": seg_words,
            })
        probs = [w["probability"] for w in words if w.get("probability") is not None]
        avg_prob = sum(probs) / len(probs) if probs else 0.0
        return {
            "language": getattr(info, "language", language),
            "language_probability": round(float(getattr(info, "language_probability", 0.0)), 4)
            if getattr(info, "language_probability", None) is not None else None,
            "full_text": " ".join(s["text"] for s in segments).strip(),
            "segments": segments,
            "words": words,
            "avg_word_probability": round(avg_prob, 4),
        }

    plain_res = _run(raw_16k)
    vocal_res = _run(vocal_16k)
    # Prefer the copy that yields cleaner confidence and fuller word coverage.
    chosen_label = "raw_16k"
    chosen = plain_res
    if len(vocal_res["words"]) > len(plain_res["words"]) * 1.05 or (
        len(vocal_res["words"]) >= len(plain_res["words"])
        and vocal_res["avg_word_probability"] > plain_res["avg_word_probability"] + 0.02
    ):
        chosen = vocal_res
        chosen_label = "vocal_filtered_16k"

    return {
        "backend": f"faster-whisper:{model_size}",
        "chosen_source": chosen_label,
        "plain_stats": {"word_count": len(plain_res["words"]), "avg_prob": plain_res["avg_word_probability"], "text": plain_res["full_text"]},
        "vocal_stats": {"word_count": len(vocal_res["words"]), "avg_prob": vocal_res["avg_word_probability"], "text": vocal_res["full_text"]},
        **chosen,
    }


def _resolve_caption_font(root: Path, settings: Settings) -> Path:
    preferred = root / "assets/fonts/BeVietnamPro-SemiBold.ttf"
    if preferred.is_file():
        font = ImageFont.truetype(str(preferred), 32)
        if _supports_vietnamese(font):
            return preferred
    fallback = find_font(settings, root)
    if fallback is None:
        raise PipelineError("No Vietnamese-capable font found.")
    return fallback


def _run_qc_scans(media: Media, video_path: Path, duration_s: float) -> dict:
    v_res = media.ffmpeg([
        "-v", "info", "-xerror", "-i", video_path, "-map", "0:V:0", "-an",
        "-vf", "blackdetect=d=0.25:pix_th=0.10:pic_th=0.97,freezedetect=n=-55dB:d=0.8", "-f", "null", "-",
    ])
    black = [float(v) for v in re.findall(r"black_duration:([0-9.]+)", v_res.stderr)]
    freezes = [float(v) for v in re.findall(r"freeze_start: ([0-9.]+)", v_res.stderr)]

    a_res = media.ffmpeg([
        "-v", "info", "-xerror", "-i", video_path, "-map", "0:a:0", "-vn",
        "-af", "silencedetect=n=-45dB:d=0.5,volumedetect", "-f", "null", "-",
    ])
    silence_total = sum(float(v) for v in re.findall(r"silence_duration: ([0-9.]+)", a_res.stderr))
    peaks = re.findall(r"max_volume: ([+-]?\d+(?:\.\d+)?) dB", a_res.stderr)
    max_vol_db = float(peaks[-1]) if peaks else None
    return {
        "black_intervals": len(black),
        "freeze_intervals": len(freezes),
        "audio_silence_total_s": round(silence_total, 3),
        "audio_max_volume_db": max_vol_db,
        "clipping_free": max_vol_db is not None and max_vol_db < 0.0,
        "excess_black": bool(black and max(black) >= 0.5),
        "excess_silence": silence_total >= duration_s * 0.85,
    }


def produce_loop_video(
    root: Path,
    input_dir: Path,
    output_dir: Path,
    *,
    work_dir: Path | None = None,
    whisper_model: str = "medium",
    language: str | None = None,
    word_timestamps_path: Path | None = None,
    y_ratio: float = 0.445,
) -> dict:
    """Produce a complete 9:16 TikTok MP4 from audio + loopable video + single-word ASS captions."""
    root = root.resolve()
    input_dir = input_dir.resolve()
    output_dir = output_dir.resolve()
    work_dir = (work_dir or (root / "workspace" / output_dir.name)).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    work_dir.mkdir(parents=True, exist_ok=True)
    previews_dir = work_dir / "previews"
    previews_dir.mkdir(parents=True, exist_ok=True)

    settings = load_settings(root)
    media = Media(settings, root)

    audio_candidates = [p for p in sorted(input_dir.iterdir()) if p.is_file() and p.suffix.lower() in {".wav", ".mp3", ".m4a", ".flac", ".aac"}]
    video_candidates = [p for p in sorted(input_dir.iterdir()) if p.is_file() and p.suffix.lower() in {".mp4", ".mov", ".mkv", ".webm"}]
    if not audio_candidates or not video_candidates:
        raise PipelineError(f"Expected audio and video files in {input_dir}")
    audio_path = input_dir / "audio.wav" if (input_dir / "audio.wav").is_file() else audio_candidates[0]
    video_path = video_candidates[0]

    a_probe = media.probe(audio_path)
    v_probe = media.probe(video_path)
    if not a_probe.get("audio") or not v_probe.get("video"):
        raise PipelineError("Missing valid audio or video stream in inputs.")
    media.decode(audio_path, video=False)
    media.decode(video_path, audio=False)

    audio_dur = float(a_probe["audio"]["duration_s"] or a_probe["duration_s"])
    video_dur = float(v_probe["video"]["duration_s"] or v_probe["duration_s"])
    fps = int(settings["video"]["fps"])  # 30
    width = int(settings["video"]["width"])  # 1080
    height = int(settings["video"]["height"])  # 1920
    sample_rate = int(settings["audio"]["sample_rate"])  # 48000
    total_frames = max(1, round(audio_dur * fps))
    target_dur = total_frames / fps

    loudness = _measure_loudness(media, audio_path)
    silences = _measure_silences(media, audio_path, -38.0, 0.35, audio_dur)

    with TemporaryDirectory(prefix=".loop-prod-", dir=work_dir) as tmp:
        scratch = Path(tmp)
        if word_timestamps_path is not None:
            payload = read_json(word_timestamps_path.resolve())
            raw_words = payload.get("words", [])
            transcript_text = payload.get("transcript") or " ".join(w["word"] for w in raw_words)
            asr_info = {
                "backend": payload.get("asr_backend", "supplied_word_timestamps"),
                "chosen_source": payload.get("chosen_source", "user_verified"),
                "language": payload.get("language", language or "vi"),
                "language_probability": payload.get("language_probability"),
                "segments": payload.get("segments", []),
            }
        else:
            asr_info = transcribe_word_level(
                media, audio_path, audio_dur, scratch, model_size=whisper_model, language=language
            )
            raw_words = asr_info["words"]
            transcript_text = asr_info["full_text"]

        words = normalize_word_timestamps(raw_words, audio_dur)
        transcript_text = " ".join(w["word"] for w in words).strip() or transcript_text

        font_path = _resolve_caption_font(root, settings)
        font_family, font_style = ImageFont.truetype(str(font_path), 32).getname()

        ass_content = build_single_word_ass(
            words,
            font_path=font_path,
            width=width,
            height=height,
            y_ratio=y_ratio,
        )
        ass_out = output_dir / "captions.ass"
        write_single_word_ass(ass_out, ass_content)
        ass_check = verify_single_word_exclusivity(ass_out, target_dur)

        # Prepare untouched master audio (no BGM/SFX/voiceover added, 1.0x speed, no clipping).
        master_wav = scratch / "master_audio.wav"
        media.ffmpeg([
            "-v", "error", "-xerror", "-y", "-i", audio_path,
            "-map", "0:a:0", "-vn",
            "-af", f"aresample={sample_rate},aformat=sample_fmts=fltp:channel_layouts=stereo,"
                   f"apad=whole_dur={target_dur:.6f},atrim=duration={target_dur:.6f},asetpts=PTS-STARTPTS",
            "-c:a", "pcm_s24le", master_wav,
        ])

        # Stage captions & fonts into scratch for reliable libass resolution.
        shutil.copyfile(ass_out, scratch / "captions.ass")
        (scratch / "fonts").mkdir()
        shutil.copyfile(font_path, scratch / "fonts" / font_path.name)

        # Build video pipeline: mute MP4 audio (-an), preserve 1.0x swing speed, trim or loop cleanly.
        needs_loop = audio_dur > video_dur + 1e-4
        loop_count = max(1, math.ceil(audio_dur / video_dur)) if needs_loop else 1
        video_inputs = ["-stream_loop", str(loop_count - 1), "-i", video_path] if needs_loop else ["-i", video_path]
        vf_chain = ",".join([
            _resize(width, height, "pad"),
            f"fps={fps}:start_time=0",
            "format=yuv420p",
            f"tpad=stop_mode=clone:stop={max(2, round(0.15 * fps))}",
            f"trim=end_frame={total_frames}",
            _clock(fps),
            "ass=filename=captions.ass:fontsdir=fonts",
            "setsar=1",
            "format=yuv420p",
        ])

        final_mp4 = output_dir / "final_video.mp4"
        with temporary_output(final_mp4) as temp_mp4:
            media.ffmpeg([
                "-y", "-xerror",
                *video_inputs, "-i", master_wav,
                "-filter_complex", f"[0:V:0]{vf_chain}[vout]",
                "-map", "[vout]", "-map", "1:a:0", "-map_metadata", "-1",
                "-c:v", "libx264", "-preset", "medium", "-crf", "19",
                "-pix_fmt", "yuv420p", "-r", str(fps), "-fps_mode", "cfr",
                "-c:a", "aac", "-ar", str(sample_rate), "-b:a", "192k",
                "-movflags", "+faststart",
                temp_mp4,
            ], cwd=scratch)

    # Probe, decode, and run full technical QC on the final MP4.
    final_probe = media.probe(final_mp4)
    media.decode(final_mp4)
    qc_scans = _run_qc_scans(media, final_mp4, target_dur)

    # Extract inspection stills across opening, active speech words, silence gap (if any), and ending.
    sample_times: list[tuple[str, float]] = [("opening", 0.05)]
    if words:
        for label_idx, w_idx in enumerate((0, len(words) // 4, len(words) // 2, (3 * len(words)) // 4, len(words) - 1), 1):
            w = words[min(len(words) - 1, w_idx)]
            mid = min(target_dur - 0.05, max(0.05, (w["start_s"] + w["end_s"]) / 2))
            sample_times.append((f"word_{label_idx:02d}_{w['index']:03d}", round(mid, 3)))
    sample_times.append(("ending", max(0.05, target_dur - 0.08)))
    extracted_frames: list[dict] = []
    for label, ts in sample_times:
        img_out = previews_dir / f"{label}.png"
        media.frame(final_mp4, img_out, ts)
        extracted_frames.append({"label": label, "time_s": ts, "path": relative(root, img_out)})

    # Write deliverables in output_dir
    transcript_out = output_dir / "transcript.txt"
    write_text(transcript_out, transcript_text + "\n")

    word_ts_payload = {
        "schema_version": 1,
        "source_audio": relative(root, audio_path),
        "audio_sha256": sha256(audio_path),
        "duration_s": round(audio_dur, 6),
        "language": asr_info.get("language"),
        "language_probability": asr_info.get("language_probability"),
        "asr_backend": asr_info.get("backend"),
        "chosen_source": asr_info.get("chosen_source"),
        "transcript": transcript_text,
        "word_count": len(words),
        "silences": silences,
        "segments": asr_info.get("segments", []),
        "words": [
            {k: v for k, v in w.items() if k not in {"start_cs", "end_cs"}}
            for w in words
        ],
    }
    write_json(output_dir / "word_timestamps.json", word_ts_payload)

    timeline_payload = {
        "schema_version": 1,
        "production_mode": "audio_first_single_word_loop",
        "generated_at": _now(),
        "master_audio": {
            "path": relative(root, audio_path),
            "sha256": sha256(audio_path),
            "duration_s": round(audio_dur, 6),
            "sample_rate": a_probe["audio"]["sample_rate"],
            "channels": a_probe["audio"]["channels"],
            "loudness": loudness,
            "extra_music_added": False,
            "extra_sfx_added": False,
            "voiceover_added": False,
        },
        "source_video": {
            "path": relative(root, video_path),
            "sha256": sha256(video_path),
            "duration_s": round(video_dur, 6),
            "source_resolution": f"{v_probe['video']['width']}x{v_probe['video']['height']}",
            "source_fps": v_probe["video"]["fps"],
            "audio_muted": True,
            "speed": 1.0,
            "action": "loop" if needs_loop else "trim",
            "loop_count": loop_count,
            "trim_end_s": round(target_dur, 6),
        },
        "captions": {
            "style": "single_word_dynamic",
            "ass_path": relative(root, ass_out),
            "font_file": relative(root, font_path),
            "font_family": f"{font_family} ({font_style})",
            "y_ratio": y_ratio,
            "y_px": round(height * y_ratio),
            "word_count": len(words),
            "exclusivity_verified": ass_check,
        },
        "export": {
            "path": relative(root, final_mp4),
            "width": width,
            "height": height,
            "fps": fps,
            "total_frames": total_frames,
            "duration_s": round(target_dur, 6),
            "video_codec": "h264",
            "pixel_format": "yuv420p",
            "crf": 19,
            "audio_codec": "aac",
            "audio_sample_rate": sample_rate,
            "faststart": True,
        },
    }
    write_json(output_dir / "edit_timeline.json", timeline_payload)

    v_out = final_probe["video"] or {}
    a_out = final_probe["audio"] or {}
    av_diff = abs((v_out.get("duration_s") or 0) - (a_out.get("duration_s") or 0))
    audio_match_diff = abs((final_probe.get("duration_s") or 0) - audio_dur)
    checks = [
        ("PASS" if (v_out.get("width"), v_out.get("height")) == (1080, 1920) else "FAIL",
         "Resolution 9:16", f"{v_out.get('width')}x{v_out.get('height')}"),
        ("PASS" if abs((v_out.get("fps") or 0) - 30) < 0.02 else "FAIL",
         "Frame rate", f"{v_out.get('fps')} FPS"),
        ("PASS" if v_out.get("codec") == "h264" and v_out.get("pixel_format") == "yuv420p" else "FAIL",
         "Video codec & pixel format", f"{v_out.get('codec')}/{v_out.get('pixel_format')}"),
        ("PASS" if a_out.get("codec") == "aac" and int(a_out.get("sample_rate") or 0) == sample_rate else "FAIL",
         "Audio codec", f"{a_out.get('codec')} {a_out.get('sample_rate')} Hz"),
        ("PASS" if audio_match_diff <= 0.05 and av_diff <= 0.05 else "FAIL",
         "A/V & master audio duration sync",
         f"final={final_probe['duration_s']:.3f}s, master_audio={audio_dur:.3f}s, A/V_diff={av_diff:.4f}s"),
        ("PASS" if not qc_scans["excess_black"] else "FAIL",
         "Black frames", f"{qc_scans['black_intervals']} black interval(s) >= 0.25s"),
        ("PASS" if qc_scans["clipping_free"] else "FAIL",
         "Audio clipping check", f"max_volume={qc_scans['audio_max_volume_db']} dB (< 0 dBFS)"),
        ("PASS" if ass_check["all_single_word"] and ass_check["zero_overlaps"] else "FAIL",
         "Single-word caption exclusivity",
         f"{ass_check['event_count']} single-word cues, 0 overlaps, font={font_family} {font_style}"),
    ]
    md = [
        "# Quality Report — motivation_01",
        "",
        f"- **Final video:** `{relative(root, final_mp4)}`",
        f"- **Master audio:** `{relative(root, audio_path)}` (`{audio_dur:.3f}s`, `integrated_lufs={loudness['integrated_lufs']}`, `true_peak={loudness['true_peak_dbtp']} dBTP`)",
        f"- **Source video:** `{relative(root, video_path)}` (`{video_dur:.3f}s` -> `{timeline_payload['source_video']['action']}` at `1.0x` speed, MP4 audio muted)",
        f"- **Language / ASR:** `{asr_info.get('language')}` (`prob={asr_info.get('language_probability')}`), backend=`{asr_info.get('backend')}`, words=`{len(words)}`",
        "",
        "## Automated Checks",
        "",
        *[f"- **{st}** {name} — {detail}" for st, name, detail in checks],
        "",
        "## Transcript",
        "",
        transcript_text,
        "",
        "## Visual Inspection Frames",
        "",
        *[f"- `{row['label']}` ({row['time_s']:.2f}s) — `{row['path']}`" for row in extracted_frames],
    ]
    write_text(output_dir / "quality_report.md", "\n".join(md) + "\n")
    return {
        "final_video": final_mp4,
        "output_dir": output_dir,
        "transcript": transcript_text,
        "word_count": len(words),
        "checks": checks,
        "frames": extracted_frames,
        "asr_info": asr_info,
    }
