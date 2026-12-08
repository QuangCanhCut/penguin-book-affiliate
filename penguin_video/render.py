"""Render a frame-aligned edit with FFmpeg and validate it before promotion."""

from __future__ import annotations

import math
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

from .config import Settings
from .io_utils import PipelineError, temporary_output
from .media_utils import Media
from .paths import EpisodePaths, resolve_repo


def render_profile(settings: Settings, preview: bool = False) -> tuple[int, int, int]:
    """Return the even-pixel output width, height and FPS for the requested profile."""
    video = settings["video"]
    scale = settings["preview"]["scale"] if preview else 1
    units = math.gcd(video["width"] // 2, video["height"] // 2)
    scaled_units = max(1, round(units * scale))
    return video["width"] // units * scaled_units, video["height"] // units * scaled_units, video["fps"]


def _clock(fps: int) -> str:
    # Reestablish both the exact timestamps and the CFR metadata that xfade requires.
    return f"settb=expr=1/{fps},setpts=N,fps={fps}:start_time=0:eof_action=pass"


def _resize(width: int, height: int, policy: str) -> str:
    # Use display aspect ratio in the dimensions before replacing anamorphic SAR.
    # Unknown sample aspect ratio is treated as square pixels.
    display = "if(gt(sar,0),dar,a)"
    comparison = "lt" if policy == "crop" else "gt"
    limit_width = f"{comparison}({display},{width}/{height})"
    scaled_width = f"if({limit_width},{width},max(2,2*round({height}*{display}/2)))"
    scaled_height = f"if({limit_width},max(2,2*round({width}/{display}/2)),{height})"
    filters = f"scale=w='{scaled_width}':h='{scaled_height}':flags=lanczos,setsar=1"
    if policy == "crop":
        return f"{filters},crop={width}:{height}"
    return f"{filters},pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black"


def _shot_graph(index: int, shot: dict, width: int, height: int, fps: int, policy: str) -> str:
    frames = shot["frames"]
    hold_frames = math.ceil(shot["hold_s"] * fps)
    filters = [
        f"trim=start={shot['source_in_s']:.9f}:end={shot['source_out_s']:.9f}",
        f"setpts=(PTS-STARTPTS)/{shot['speed']:.9f}",
        _resize(width, height, policy),
        f"fps={fps}:start_time=0",
        "format=yuv420p",
        # Trimming a lower-FPS source at both ends can lose a few output frames at the boundaries.
        f"tpad=stop_mode=clone:stop={hold_frames + max(2, math.ceil(0.12 * fps))}",
        f"trim=end_frame={frames}",
    ]
    if shot["zoom"] and frames > 1:
        filters.append(
            f"zoompan=z='1+0.035*on/{frames - 1}':x='iw/2-iw/zoom/2':"
            f"y='ih/2-ih/zoom/2':d=1:s={width}x{height}:fps={fps}"
        )
    filters.append(_clock(fps))
    return f"[{index}:V:0]{','.join(filters)}[v{index}]"


def _normalize_scene(paths: EpisodePaths, scene: dict, settings: Settings, media: Media,
                     scratch: Path, index: int, profile: tuple[int, int, int]) -> str:
    width, height, fps = profile
    output = f"shot-{index:04d}.mp4"
    graph = []
    inputs = []
    for number, shot in enumerate(scene["segments"]):
        path = resolve_repo(paths.root, shot["path"])
        inputs.extend(["-threads", "2", "-i", path])
        graph.append(_shot_graph(number, shot, width, height, fps, settings["video"]["crop_policy"]))
    count = len(scene["segments"])
    if count > 1:
        labels = "".join(f"[v{number}]" for number in range(count))
        graph.append(f"{labels}concat=n={count}:v=1:a=0,{_clock(fps)}[vout]")
    media.ffmpeg([
        "-xerror", *inputs, "-filter_complex_threads", "1", "-filter_complex", ";".join(graph),
        "-map", "[v0]" if count == 1 else "[vout]", "-an", "-map_metadata", "-1",
        "-c:v", "libx264", "-threads", "2", "-preset", "ultrafast", "-crf", "0",
        "-pix_fmt", "yuv420p", "-r", str(fps), "-fps_mode", "cfr", output,
    ], cwd=scratch)
    probe = media.probe(scratch / output)
    expected = (scene["end_frame"] - scene["start_frame"]) / fps
    actual = (probe["video"] or {}).get("duration_s") or probe["duration_s"]
    if not probe["video"] or abs(expected - actual) > 0.5 / fps:
        raise PipelineError(
            f"{scene['scene_id']}: footage covers {actual:.3f}s of the planned {expected:.3f}s after normalization. "
            "Inspect source trims or supply a longer clip."
        )
    return output


def _scene_graph(scenes: list[dict], fps: int) -> tuple[list[str], str]:
    filters = [f"[{index}:v:0]{_clock(fps)}[s{index}]" for index in range(len(scenes))]
    current = "[s0]"
    for index, scene in enumerate(scenes[1:], 1):
        if scene["overlap_frames"]:
            duration = scene["overlap_frames"] / fps
            start = scene["start_frame"] / fps
            effect_name = "fadeblack" if scene.get("transition_in") == "fadeblack" else "fade"
            effect = f"xfade=transition={effect_name}:duration={duration:.9f}:offset={start:.9f}"
        else:
            effect = "concat=n=2:v=1:a=0"
        filters.append(f"{current}[s{index}]{effect},{_clock(fps)}[join{index}]")
        current = f"[join{index}]"
    return filters, current


def _prepare_cover(root: Path, cover: dict, width: int, height: int, path: Path) -> tuple[int, int]:
    source = resolve_repo(root, cover["path"])
    try:
        with Image.open(source) as image:
            image = ImageOps.exif_transpose(image).convert("RGBA")
            box = (max(1, round(cover["width"] * width)), max(1, round(cover["height"] * height)))
            image = ImageOps.contain(image, box, Image.Resampling.LANCZOS)
            w, h = image.size
            r, g, b, a = image.split()
            r = r.point(lambda v: round(v * 0.98))
            g = g.point(lambda v: round(v * 0.96))
            b = b.point(lambda v: round(v * 0.91))
            radius = max(2, round(min(w, h) * 0.055))
            mask = Image.new("L", (w, h), 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
            card = Image.merge("RGBA", (r, g, b, ImageChops.multiply(a, mask)))
            ImageDraw.Draw(card).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, outline=(216, 203, 184, 210), width=1)
            pad = max(4, round(min(w, h) * 0.08))
            dx, dy = max(1, pad // 4), max(2, pad // 3)
            shadow = Image.new("RGBA", (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
            ImageDraw.Draw(shadow).rounded_rectangle(
                (pad + dx, pad + dy, pad + dx + w - 1, pad + dy + h - 1), radius=radius, fill=(30, 22, 16, 115)
            )
            canvas = shadow.filter(ImageFilter.GaussianBlur(radius=max(2, pad // 2)))
            canvas.alpha_composite(card, (pad, pad))
            canvas.save(path, format="PNG")
            return (
                round(cover["x"] * width) + (box[0] - w) // 2 - pad,
                round(cover["y"] * height) + (box[1] - h) // 2 - pad,
            )
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise PipelineError(f"Could not read supplied cover image {cover['path']}: {exc}") from exc


def _cover_graph(paths: EpisodePaths, timeline: dict, scratch: Path, inputs: list[str], graph: list[str],
                 current: str, width: int, height: int, fps: int) -> str:
    index = sum(1 for arg in inputs if arg == "-i")
    for scene in timeline["scenes"]:
        cover = scene["cover_overlay"]
        if not cover:
            continue
        file = f"cover-{index:04d}.png"
        x, y = _prepare_cover(paths.root, cover, width, height, scratch / file)
        start = cover["start_s"]
        end = cover["end_s"]
        dur = max(1 / fps, end - start)
        fade_d = min(0.4, dur / 4)
        inputs.extend(["-loop", "1", "-framerate", str(fps), "-t", f"{dur:.9f}", "-itsoffset", f"{start:.9f}", "-i", file])
        graph.append(
            f"[{index}:v:0]format=rgba,fade=t=in:st={start:.9f}:d={fade_d:.9f}:alpha=1,"
            f"fade=t=out:st={end - fade_d:.9f}:d={fade_d:.9f}:alpha=1[cov{index}]"
        )
        graph.append(
            f"{current}[cov{index}]overlay=x={x}:y={y}:eof_action=pass:"
            f"enable='gte(t,{start:.9f})*lt(t,{end:.9f})'[overlay{index}]"
        )
        current = f"[overlay{index}]"
        index += 1
    return current


def _stage_captions(paths: EpisodePaths, scratch: Path, settings: Settings) -> str | None:
    captions = paths.subtitles / "subtitles.ass"
    if not captions.is_file() or captions.stat().st_size == 0:
        raise PipelineError("Missing subtitles/subtitles.ass. Run the subtitle stage first.")
    content = captions.read_text(encoding="utf-8-sig")
    if not any(line.startswith("Dialogue:") for line in content.splitlines()):
        return None
    shutil.copyfile(captions, scratch / "captions.ass")
    fonts = resolve_repo(paths.root, settings["subtitles"]["font_dir"])
    if fonts.is_dir():
        (scratch / "fonts").mkdir()
        for font in fonts.iterdir():
            if (font.is_file() and font.resolve().is_relative_to(fonts)
                    and font.suffix.lower() in {".ttf", ".otf", ".ttc", ".otc"}):
                shutil.copyfile(font, scratch / "fonts" / font.name)
        return "ass=filename=captions.ass:fontsdir=fonts"
    # The ASS path stays relative and ASCII, regardless of where the episode directory resides.
    return "ass=filename=captions.ass"


def _validate_render(media: Media, file: Path, timeline: dict, settings: Settings,
                     profile: tuple[int, int, int]) -> None:
    width, height, fps = profile
    probe = media.probe(file)
    video = probe["video"] or {}
    audio = probe["audio"] or {}
    if (video.get("width"), video.get("height"), video.get("codec"), video.get("pixel_format")) != (
        width, height, "h264", "yuv420p",
    ) or abs((video.get("fps") or 0) - fps) > 0.01:
        raise PipelineError("FFmpeg output does not meet the requested video profile.")
    if audio.get("codec") != "aac":
        raise PipelineError("FFmpeg output does not contain the expected AAC audio stream.")
    if audio.get("sample_rate") and int(audio["sample_rate"]) != settings["audio"]["sample_rate"]:
        raise PipelineError("FFmpeg output does not have the requested audio sample rate.")
    expected = timeline["total_frames"] / fps
    video_duration = video.get("duration_s") or probe["duration_s"]
    audio_duration = audio.get("duration_s") or probe["duration_s"]
    if abs(video_duration - expected) > 0.5 / fps or abs(audio_duration - expected) > 1 / fps + 0.02:
        raise PipelineError(f"FFmpeg output durations do not match the {expected:.3f}s timeline.")
    media.decode(file)


def render_video(paths: EpisodePaths, timeline: dict, settings: Settings, media: Media,
                 preview: bool = False) -> Path:
    """Render and verify a working draft for technical and visual review."""
    video = settings["video"]
    profile = width, height, fps = render_profile(settings, preview)
    settings_profile = settings["preview"] if preview else video
    if timeline["fps"] != fps:
        raise PipelineError("Timeline frame rate differs from render settings. Rebuild the timeline.")
    if video["crop_policy"] == "crop" and timeline.get("crop_approved") is not True:
        raise PipelineError("Cropping requires crop_approved: true in the edit plan. Use pad to preserve the entire image.")
    audio = paths.audio / "final_audio.wav"
    if not audio.is_file() or audio.stat().st_size == 0:
        raise PipelineError("Missing audio/final_audio.wav. Run the audio mix stage first.")
    paths.renders.mkdir(parents=True, exist_ok=True)
    output = paths.renders / ("preview.mp4" if preview else "draft.mp4")
    with TemporaryDirectory(prefix="ffmpeg-", dir=paths.renders) as work:
        scratch = Path(work)
        captions = _stage_captions(paths, scratch, settings)
        scenes = timeline["scenes"]
        inputs = []
        for index, scene in enumerate(scenes):
            inputs.extend(["-i", _normalize_scene(paths, scene, settings, media, scratch, index, profile)])
        graph, current = _scene_graph(scenes, fps)
        current = _cover_graph(paths, timeline, scratch, inputs, graph, current, width, height, fps)
        audio_index = sum(1 for arg in inputs if arg == "-i")
        frame_count = timeline["total_frames"]
        duration = frame_count / fps
        fade_in = min(video["fade_in_s"], duration / 2)
        fade_out = min(video["fade_out_s"], duration / 2)
        finish = [captions] if captions else []
        if fade_in:
            finish.append(f"fade=t=in:st=0:d={fade_in:.9f}")
        if fade_out:
            finish.append(f"fade=t=out:st={duration - fade_out:.9f}:d={fade_out:.9f}")
        finish.extend([f"trim=end_frame={frame_count}", "setsar=1", "format=yuv420p"])
        graph.append(f"{current}{','.join(finish)}[out]")
        with temporary_output(output) as temp:
            media.ffmpeg([
                "-y", "-xerror", *inputs, "-i", audio, "-filter_complex_threads", "1", "-filter_complex", ";".join(graph),
                "-map", "[out]", "-map", f"{audio_index}:a:0", "-map_metadata", "-1",
                "-c:v", "libx264", "-threads", "4", "-preset", settings_profile["preset"],
                "-crf", str(settings_profile["crf"]), "-pix_fmt", "yuv420p", "-r", str(fps), "-fps_mode", "cfr",
                "-c:a", "aac", "-ar", str(settings["audio"]["sample_rate"]), "-b:a", "192k",
                "-movflags", "+faststart", temp,
            ], cwd=scratch)
            _validate_render(media, temp, timeline, settings, profile)
    return output
