"""Automated media checks and evidence for human review."""

import math
import re
from pathlib import Path

from .assets import check, report_markdown
from .io_utils import PipelineError, digest, read_json, sha256, write_json, write_text
from .paths import relative, resolve_repo
from .render import render_profile
from .subtitles import validate_subtitle_timing

CREATIVE_FILES = ("book_analysis.md", "script.md", "storyboard.md", "muse_prompts.md", "publishing.md")
AUDIO_FIRST_FILES = ("audio_analysis.json", "emotional_arc.json", "storyboard.md", "scene_plan.json", "muse_prompts.md")
REVIEW = [
    "Đối chiếu từng cảnh với storyboard, nhân vật, ánh sáng và chuyển động.",
    "Xem mở đầu, các điểm cắt, insight, CTA và khung cuối để kiểm tra nhịp kể.",
    "Kiểm tra dấu tiếng Việt, đồng bộ lời đọc và vị trí phụ đề trên giao diện TikTok dự kiến.",
    "Nghe trên loa điện thoại để kiểm tra phát âm và độ rõ của lời đọc, nhạc nền và SFX.",
    "Kiểm tra đúng ấn bản bìa, nguồn sách, sản phẩm liên kết và công bố tiếp thị liên kết.",
    "Xác nhận quyền sử dụng thương mại đối với hình ảnh, clip, bìa, giọng đọc, nhạc và SFX đã dùng.",
]
AUDIO_FIRST_REVIEW = [
    "Đối chiếu từng cảnh với storyboard, tính nhất quán của nhân vật chim cánh cụt (tỷ lệ, kính tròn, áo len kem), bối cảnh và ánh sáng.",
    "Kiểm tra hook 3 giây đầu, nhịp cao trào, visual metaphors và sự đồng bộ cảm xúc với âm thanh gốc.",
    "Kiểm tra dấu tiếng Việt, chính tả transcript, đồng bộ và vị trí phụ đề trên giao diện TikTok dự kiến.",
    "Nghe kiểm tra trên loa điện thoại: âm thanh gốc giữ nguyên tốc độ và sắc thái, clip Muse AI đã tắt tiếng hoàn toàn, không bị rè/clipping.",
    "Xác nhận quyền sử dụng âm thanh gốc (nhạc nền/lời thoại) và các asset tham chiếu trước khi đăng TikTok.",
]


def _seconds(value: str) -> float:
    match = re.fullmatch(r"(\d+):(\d\d):(\d\d)[,.](\d{2,3})", value.strip())
    if not match:
        raise PipelineError(f"Invalid subtitle time: {value}")
    hour, minute, second, fraction = match.groups()
    return 3600 * int(hour) + 60 * int(minute) + int(second) + int(fraction) / 10 ** len(fraction)


def _check_subtitles(paths, duration: float, requires_text: bool) -> int:
    srt = (paths.subtitles / "subtitles.srt").read_text(encoding="utf-8-sig")
    ass = (paths.subtitles / "subtitles.ass").read_text(encoding="utf-8-sig")
    srt_ranges, ass_ranges = [], []
    for group in (block for block in re.split(r"\n\s*\n", srt.strip()) if block.strip()):
        lines = group.splitlines()
        if len(lines) < 3 or not lines[0].isdigit() or " --> " not in lines[1]:
            raise PipelineError("Malformed SRT cue.")
        start, end = lines[1].split(" --> ", 1)
        srt_ranges.append({"start_s": _seconds(start), "end_s": _seconds(end)})
    for line in ass.splitlines():
        if line.startswith("Dialogue:"):
            fields = line.split(",", 9)
            if len(fields) != 10:
                raise PipelineError("Malformed ASS dialogue cue.")
            ass_ranges.append({"start_s": _seconds(fields[1]), "end_s": _seconds(fields[2])})
    validate_subtitle_timing(srt_ranges, duration)
    validate_subtitle_timing(ass_ranges, duration)
    if (requires_text and not srt_ranges) or len(srt_ranges) != len(ass_ranges):
        raise PipelineError("Subtitle files are missing cues or SRT and ASS cue counts differ.")
    return len(srt_ranges)


def _check_media(report, info, timeline, settings, preview):
    video, audio = info["video"], info["audio"]
    width, height, fps = render_profile(settings, preview)
    if not video or not audio:
        check(report, "FAIL", "Streams", "A video stream and an audio stream are both required.")
        return
    fields = {
        "Container": "mp4" in (info.get("format") or "").split(","),
        "Resolution and 9:16": (video["width"], video["height"]) == (width, height) and (width * 16 == height * 9),
        "Frame rate": math.isclose(video["fps"], fps, abs_tol=0.02),
        "Video codec and pixels": video["codec"] == "h264" and video["pixel_format"] == "yuv420p",
        "AAC audio": audio["codec"] == "aac" and audio["sample_rate"] == settings["audio"]["sample_rate"] and audio["channels"] == 2,
        "Timeline duration": abs(info["duration_s"] - timeline["duration_s"]) <= max(0.06, 2 / fps),
        "Audio/video sync length": abs(video["duration_s"] - audio["duration_s"]) <= max(0.06, 2 / fps),
    }
    for name, passed in fields.items():
        check(report, "PASS" if passed else "FAIL", name,
              f"{width}×{height} at {fps} fps, {info['duration_s']:.3f}s measured for {timeline['duration_s']:.3f}s timeline.")


def _scan(report, path, media, duration):
    video = media.ffmpeg(["-v", "info", "-xerror", "-i", path, "-map", "0:V:0", "-an",
                          "-vf", "blackdetect=d=0.25:pix_th=0.10:pic_th=0.97,freezedetect=n=-55dB:d=0.8", "-f", "null", "-"])
    black = [float(value) for value in re.findall(r"black_duration:([0-9.]+)", video.stderr)]
    # FFmpeg emits freeze_start even when the freeze ends at EOF.
    freezes = re.findall(r"freeze_start: ([0-9.]+)", video.stderr)
    status = "FAIL" if black and max(black) >= min(1.0, duration * 0.5) else "WARNING" if black else "PASS"
    check(report, status, "Black frames", f"Detected {len(black)} black interval(s) of at least 0.25s.")
    check(report, "WARNING" if freezes else "PASS", "Static frames",
          f"Detected {len(freezes)} static interval(s) of at least 0.8s; check intended holds.")
    audio = media.ffmpeg(["-v", "info", "-xerror", "-i", path, "-map", "0:a:0", "-vn",
                          "-af", "silencedetect=n=-45dB:d=0.5,volumedetect", "-f", "null", "-"])
    silent = sum(float(value) for value in re.findall(r"silence_duration: ([0-9.]+)", audio.stderr))
    peaks = re.findall(r"max_volume: ([+-]?\d+(?:\.\d+)?) dB", audio.stderr)
    peak = float(peaks[-1]) if peaks else None
    check(report, "FAIL" if peak is None or peak >= 0 else "PASS", "Clipping (sample peak)",
          f"Peak {peak} dBFS." if peak is not None else "No sample peak was measured.")
    check(report, "FAIL" if silent >= duration * 0.85 else "WARNING" if silent > duration * 0.25 else "PASS",
          "Excess silence", f"{silent:.2f}s of measured intervals below −45 dBFS.")


def _cover_check(paths, cover, frame, settings, preview) -> str:
    from PIL import Image, ImageChops, ImageOps, ImageStat

    width, height, _ = render_profile(settings, preview)
    source = resolve_repo(paths.root, cover["path"])
    if sha256(source) != cover["sha256"]:
        raise PipelineError("The cover file changed after the timeline was built.")
    with Image.open(source) as original, Image.open(frame) as still:
        box = max(1, round(width * cover["width"])), max(1, round(height * cover["height"]))
        expected = ImageOps.contain(ImageOps.exif_transpose(original).convert("RGBA"), box, Image.Resampling.LANCZOS)
        x = round(width * cover["x"]) + (box[0] - expected.width) // 2
        y = round(height * cover["y"]) + (box[1] - expected.height) // 2
        if expected.getchannel("A").getextrema()[0] < 250:
            return "REVIEW_REQUIRED"
        actual = still.convert("RGB").crop((x, y, x + expected.width, y + expected.height))
        error = sum(ImageStat.Stat(ImageChops.difference(expected.convert("RGB"), actual)).mean) / 3
        return "PASS" if error < 28 else "REVIEW_REQUIRED"


def quality_check(paths, timeline, settings, media, draft: Path, *, preview: bool, input_hash: str) -> dict:
    is_audio_first = timeline.get("production_mode") == "audio_first"
    checklist = AUDIO_FIRST_REVIEW if is_audio_first else REVIEW
    creative_files = AUDIO_FIRST_FILES if is_audio_first else CREATIVE_FILES
    report = {"checks": [], "frames": [], "manual_review": checklist, "preview": preview,
              "production_mode": timeline.get("production_mode", "script_first"),
              "script_revision": timeline["script_revision"], "draft_path": relative(paths.root, draft)}
    try:
        info = media.probe(draft)
        report.update(media=info, draft_sha256=sha256(draft))
        report["review_id"] = digest([input_hash, report["draft_sha256"], preview])
        _check_media(report, info, timeline, settings, preview)
        media.decode(draft)
        check(report, "PASS", "Decoding", "Both output streams decoded successfully.")
        _scan(report, draft, media, timeline["duration_s"])
    except (PipelineError, OSError) as exc:
        check(report, "FAIL", "Media validation", str(exc))
    for filename in creative_files:
        artifact = paths.working(filename)
        if not artifact.is_file() or not artifact.stat().st_size:
            check(report, "WARNING" if preview else "FAIL", "Creative artifact", f"Missing {filename}.")
    duration = timeline["duration_s"]
    if is_audio_first:
        af = settings["audio_first"]
        within_target = af["min_duration_s"] <= duration <= af["max_duration_s"]
        master_match = abs(duration - timeline["narration_duration_s"]) <= max(0.06, 2 / timeline["fps"])
        check(report, "PASS" if within_target else "WARNING",
              "Audio-first duration range", f"{duration:.2f}s, configured range {af['min_duration_s']}–{af['max_duration_s']}s.")
        check(report, "PASS" if master_match else "FAIL",
              "Master audio sync duration", f"{duration:.3f}s vs {timeline['narration_duration_s']:.3f}s master sound.")
    else:
        target = settings["video"]
        within_target = target["target_min_s"] <= duration <= target["target_max_s"]
        check(report, "PASS" if within_target else "WARNING" if preview else "FAIL",
              "Target duration", f"{duration:.2f}s, target {target['target_min_s']}–{target['target_max_s']}s.")
    subtitle_report_path = paths.working("subtitles/subtitle_report.json")
    subtitle_report_data = read_json(subtitle_report_path) if subtitle_report_path.is_file() else {}
    requires_text = (
        bool(subtitle_report_data.get("cue_count", 0))
        if is_audio_first
        else any(scene.get("narration_start_s") is not None for scene in timeline["scenes"])
    )
    try:
        count = _check_subtitles(paths, duration, requires_text)
        check(report, "PASS", "Subtitle timing", f"{count} matching ASS and SRT cue windows lie inside the video.")
    except (PipelineError, OSError, UnicodeError) as exc:
        check(report, "FAIL", "Subtitle timing", str(exc))
    for warning in timeline["warnings"]:
        check(report, "WARNING", "Timeline", warning)
    for warning in subtitle_report_data.get("warnings", []):
        check(report, "WARNING", "Subtitle readability", warning)
    frames = [("opening", 0, None)]
    for index, scene in enumerate(timeline["scenes"]):
        if index:
            frames.append((f"cut_{scene['scene_id']}", scene["start_s"] + scene["overlap_s"] / 2, None))
        frames.append((f"{scene['scene_id']}_{scene['beat']}", (scene["start_s"] + scene["end_s"]) / 2, None))
        if cover := scene["cover_overlay"]:
            frames.append((f"cover_{scene['scene_id']}", (cover["start_s"] + cover["end_s"]) / 2, cover))
        elif scene.get("cover_expected"):
            check(report, "WARNING" if preview else "FAIL", f"Overlay {scene['scene_id']}",
                  "Expected cover overlay is missing. Supply the image or approve a revised layout.")
    frames.append(("final", (timeline["total_frames"] - 1) / timeline["fps"], None))
    if "draft_sha256" in report:
        for label, time, cover in frames:
            frame = paths.working(f"previews/{'preview' if preview else 'draft'}/{label}.png")
            try:
                media.frame(draft, frame, time)
                report["frames"].append({"label": label, "time_s": time, "path": relative(paths.root, frame),
                                         "sha256": sha256(frame)})
                if cover:
                    status = _cover_check(paths, cover, frame, settings, preview)
                    check(report, status, f"Overlay {label}", f"See {relative(paths.root, frame)} at {time:.2f}s.")
            except (PipelineError, OSError) as exc:
                check(report, "FAIL", f"Evidence {label}", str(exc))
    report["technical_status"] = "FAIL" if any(row["status"] == "FAIL" for row in report["checks"]) else "PASS"
    report["status"] = "FAIL" if report["technical_status"] == "FAIL" else "REVIEW_REQUIRED"
    md = report_markdown("Kiểm tra kỹ thuật" + (" (Audio-first)" if is_audio_first else ""), report)
    if report.get("review_id"):
        md += f"\nMã bản dùng để duyệt `{report['review_id']}`\n"
    md += "\n## Khung hình cần xem\n\n" + "".join(
        f"- {row['label']} ({row['time_s']:.2f}s) — `{row['path']}`\n" for row in report["frames"])
    md += "\n## REVIEW_REQUIRED — kiểm tra thủ công\n\n" + "".join(f"- [ ] {item}\n" for item in checklist)
    write_json(paths.working("qc_report.json"), report)
    write_text(paths.working("quality_report.md" if is_audio_first else "qc_report.md"), md)
    return report
