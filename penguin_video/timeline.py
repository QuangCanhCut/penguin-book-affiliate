"""Translate measured narration and approved edits into frame-accurate cuts."""

import math

from .assets import inspect_image
from .io_utils import PipelineError, sha256
from .models import finite
from .paths import resolve_repo


def _frames(seconds: float, fps: int) -> int:
    return math.floor(seconds * fps + 0.5)


def _rights(value) -> bool:
    if isinstance(value, dict):
        value = value.get("status")
    return isinstance(value, str) and value.lower() in {"approved", "verified", "licensed", "original", "public_domain"}


def _transition(value) -> str:
    if value in (None, "", "none", "cut", "hard_cut", "hard cut"):
        return "cut"
    if value in ("crossfade", "cross_fade", "cross-fade", "xfade", "dissolve"):
        return "crossfade"
    if value in ("fadeblack", "fade_black", "fade-black"):
        return "fadeblack"
    raise PipelineError(f"Unsupported transition: {value}")


def _source_window(row: dict, usable_s: float, label: str) -> tuple[float, float]:
    start = finite(row.get("source_in_s", 0), f"{label}.source_in_s")
    end = finite(row["source_out_s"], f"{label}.source_out_s") if row.get("source_out_s") is not None else usable_s
    if start >= min(end, usable_s) or end > usable_s + 0.04:
        raise PipelineError(f"{label}: source range {start:.3f}–{end:.3f}s exceeds usable clip ({usable_s:.3f}s).")
    return start, min(end, usable_s)


def _segment(path: str, start: float, end: float, speed: float, frames: int, hold: int, fps: int, zoom: bool) -> dict:
    return {"path": path, "source_in_s": start, "source_out_s": min(end, start + (frames - hold) * speed / fps),
            "frames": frames, "duration_s": frames / fps, "speed": speed, "hold_s": hold / fps, "zoom": zoom}


def _fit(root, row, clip, target, fps, settings, media):
    sid = row["scene_id"]
    start, end = _source_window(row, clip["duration_s"], sid)
    speed = finite(row.get("speed", 1), f"{sid}.speed", settings["min_speed"], 1.25)
    zoom = row.get("gentle_zoom", False)
    if type(zoom) is not bool:
        raise PipelineError(f"{sid}.gentle_zoom must be a boolean")
    source = end - start
    natural = math.floor(source * fps / speed + 1e-6)
    if natural >= target:
        return [_segment(clip["path"], start, end, speed, target, 0, fps, zoom)]
    speed = min(speed, max(settings["min_speed"], source * fps / target))
    playable = math.floor(source * fps / speed + 1e-6)
    hold = target - playable
    if playable > 0 and hold <= math.floor(settings["max_hold_s"] * fps + 1e-6):
        return [_segment(clip["path"], start, end, speed, target, max(hold, 0), fps, zoom)]
    broll = row.get("broll")
    if isinstance(broll, dict) and broll.get("path") and playable > 0:
        bpath = resolve_repo(root, broll["path"])
        if broll["path"] == clip["path"] or not _rights(broll.get("rights")):
            raise PipelineError(f"{sid}: choose a different B-roll file and confirm commercial use in broll.rights.")
        info = media.probe(bpath)["video"]
        if info:
            media.decode(bpath, audio=False)
            bstart, bend = _source_window(broll, info["duration_s"], f"{sid}.broll")
            restored_speed = finite(row.get("speed", 1), f"{sid}.speed", settings["min_speed"], 1.25)
            base_frames = math.floor(source * fps / restored_speed + 1e-6)
            for primary_frames, primary_speed in ((base_frames, restored_speed), (playable, speed)):
                needed = target - primary_frames
                if primary_frames > 0 and math.floor((bend - bstart) * fps + 1e-6) >= needed:
                    return [_segment(clip["path"], start, end, primary_speed, primary_frames, 0, fps, zoom),
                            _segment(broll["path"], bstart, bend, 1, needed, 0, fps, False)]
    deficit = max(1, hold - math.floor(settings["max_hold_s"] * fps + 1e-6))
    raise PipelineError(f"{sid}: at least {deficit / fps:.2f}s more on-screen Muse footage is needed. "
                        "Provide a longer take or approved B-roll; narration was preserved.")


def _timings(data, timings: dict, fps: int) -> tuple[list[int], int]:
    rows = timings.get("scenes", [])
    if [row.get("scene_id") for row in rows] != [scene["scene_id"] for scene in data.scenes]:
        raise PipelineError("Narration timestamps do not match the approved scene order.")
    measured = finite(timings.get("duration_s"), "voiceover.duration_s", 1 / fps)
    total = math.ceil(measured * fps - 1e-7)
    boundaries = [0]
    previous = 0
    for index, row in enumerate(rows):
        start = finite(row.get("start_s"), "narration start_s")
        end = finite(row.get("end_s"), "narration end_s", start, measured + 0.035)
        if abs(start - previous) > 0.035:
            raise PipelineError(f"{row['scene_id']}: discontinuous measured narration windows.")
        frame_end = total if index == len(rows) - 1 else _frames(end, fps)
        if frame_end <= boundaries[-1]:
            raise PipelineError(f"{row['scene_id']}: narration slot has no video frames.")
        boundaries.append(frame_end)
        previous = end
    if abs(previous - measured) > 0.035:
        raise PipelineError("Narration scene windows do not cover the full measured voiceover.")
    return boundaries, total


def _fades(rows: list, boundaries: list, fps: int, settings: dict) -> list[tuple[int, int]]:
    # A fade straddles the audio cut. Adjacent fades share at most the two halves
    # of a short scene, so a frame can never intersect three shots.
    fades = [(0, 0)]
    for index, row in enumerate(rows[1:], 1):
        kind = _transition(row.get("transition_in", settings["transition"]))
        request = finite(row.get("overlap_s", settings["overlap_s"]), "overlap_s", 0, settings["max_crossfade_s"]) if kind in {"crossfade", "fadeblack"} else 0
        frames = min(_frames(request, fps), boundaries[index] - boundaries[index - 1] - 1,
                     boundaries[index + 1] - boundaries[index] - 1)
        fades.append((frames // 2, frames - frames // 2))
    fades.append((0, 0))
    return fades


def _music(root, plan: dict, duration: float, warnings: list, settings: dict):
    value = plan.get("path")
    if value is None:
        warnings.append("No approved music track selected.")
        return None
    path = resolve_repo(root, value, root / "assets/music")
    if not _rights(plan.get("rights")) or not path.is_file():
        warnings.append(f"Music omitted because the file or commercial approval is missing: {value}")
        return None
    if type(plan.get("ducking", True)) is not bool:
        raise PipelineError("music.ducking must be true or false")
    start = finite(plan.get("start_s", 0), "music.start_s", 0, duration)
    end = finite(plan.get("end_s", duration), "music.end_s", start, duration)
    if end <= start:
        raise PipelineError("music.end_s must be greater than start_s")
    return {"path": value, "start_s": start, "end_s": end, "ducking": plan.get("ducking", True),
            "offset_s": finite(plan.get("offset_s", 0), "music.offset_s"),
            "gain": finite(plan.get("gain", settings["music_gain"]), "music.gain", 0, 1)}


def _audio_events(root, row, clip, built, settings, warnings, *, force_mute_source: bool = False):
    events = []
    sid, start, duration = row["scene_id"], built["start_s"], built["duration_s"]
    for kind in ("ambience", "sfx"):
        requested = row.get(kind)
        if requested is None and row.get(f"{kind}_path"):
            requested = {"path": row[f"{kind}_path"], "gain": row.get(f"{kind}_gain", settings[f"{kind}_gain"]),
                         "rights": row.get(f"{kind}_rights"), "at_s": row.get(f"{kind}_offset_s", 0)}
        if not requested:
            continue
        for event in requested if isinstance(requested, list) else [requested]:
            if not isinstance(event, dict) or not event.get("path"):
                raise PipelineError(f"{sid}.{kind}: use an object with an exact asset path and rights.")
            value = event["path"]
            path = resolve_repo(root, value, root / "assets/sfx")
            if not _rights(event.get("rights")) or not path.is_file():
                warnings.append(f"{sid}: {kind} omitted because file or commercial approval is missing: {value}")
                continue
            offset = finite(event.get("at_s", 0), f"{sid}.{kind}.at_s", 0, duration)
            length = finite(event.get("duration_s", duration - offset), f"{sid}.{kind}.duration_s", 0, duration - offset)
            if length > 0:
                events.append({"kind": kind, "path": value, "start_s": start + offset, "end_s": start + offset + length,
                               "source_in_s": finite(event.get("source_in_s", 0), "sfx.source_in_s"),
                               "gain": finite(event.get("gain", settings[f"{kind}_gain"]), f"{kind}.gain", 0, 1),
                               "speed": 1, "loop": kind == "ambience" and event.get("loop", True) is True})
    source = row.get("source_audio")
    if isinstance(source, dict) and source.get("clean_ambience") is True and not force_mute_source:
        if clip.get("audio_usable") and _rights(source.get("rights")):
            segment = built["segments"][0]
            events.append({"kind": "source", "path": clip["path"], "start_s": start,
                           "end_s": start + segment["duration_s"] - segment["hold_s"],
                           "source_in_s": segment["source_in_s"], "speed": segment["speed"], "loop": False,
                           "gain": finite(source.get("gain", settings["ambience_gain"]), "source_audio.gain", 0, 1)})
        else:
            warnings.append(f"{sid}: original audio was muted because clean, permitted ambience could not be confirmed.")
    return events


def _cover(root, row, scene, built, warnings):
    overlay = row.get("cover_overlay")
    if overlay is False or isinstance(overlay, dict) and overlay.get("enabled") is False:
        return None
    if overlay is not None and not isinstance(overlay, dict):
        raise PipelineError(f"{scene['scene_id']}.cover_overlay must be an object or false")
    asset = (overlay or {}).get("path", scene.get("cover_path"))
    if overlay is None and scene["beat"] not in {"insight", "cta"}:
        return None
    if not asset:
        if overlay is not None:
            warnings.append(f"{scene['scene_id']}: no verified cover image supplied.")
        return None
    path = resolve_repo(root, asset)
    if not path.is_file():
        warnings.append(f"Cover omitted because the file is missing: {asset}")
        return None
    inspect_image(path)
    overlay = overlay or {}
    duration = built["duration_s"]
    offset = finite(overlay.get("at_s", overlay.get("start_offset_s", 0)), "cover.at_s")
    # Preserve intent if the approved estimated cover window outlasts measured speech.
    if offset >= duration:
        warnings.append(f"{scene['scene_id']}: cover would start outside the measured scene; move its start earlier.")
        return None
    length = finite(overlay.get("duration_s", duration - offset), "cover.duration_s", 0.001)
    if length > duration - offset + 1e-8:
        warnings.append(f"{scene['scene_id']}: cover duration shortened to the measured scene window.")
    length = min(length, duration - offset)
    preset = overlay.get("placement", "top_left_safe")
    default_x = {"top_left_safe": 0.09, "top_right_safe": 0.59}.get(preset)
    if default_x is None and ("x" not in overlay or "y" not in overlay):
        raise PipelineError(f"{scene['scene_id']}: unknown cover placement {preset!r}; specify normalized x and y.")
    x = finite(overlay.get("x", default_x), "cover.x", 0, 1)
    y = finite(overlay.get("y", 0.14), "cover.y", 0, 1)
    return {"path": asset, "sha256": sha256(path), "start_s": built["start_s"] + offset, "end_s": built["start_s"] + offset + length,
            "x": x, "y": y, "width": finite(overlay.get("width", 0.23), "cover.width", 0.01, 1 - x),
            "height": finite(overlay.get("height", 0.30), "cover.height", 0.01, 1 - y)}


def _caption_safe_rect(edit: dict) -> dict | None:
    placement = edit.get("caption_placement")
    if not isinstance(placement, dict) or not isinstance(rect := placement.get("safe_rect"), dict):
        return None
    export = edit.get("export", {})
    width = finite(export.get("width", 1080), "export.width", 1)
    height = finite(export.get("height", 1920), "export.height", 1)
    x = finite(rect.get("x"), "caption safe_rect x", 0, width) / width
    y = finite(rect.get("y"), "caption safe_rect y", 0, height) / height
    w = finite(rect.get("width"), "caption safe_rect width", 1, width * (1 - x) + 1e-6) / width
    h = finite(rect.get("height"), "caption safe_rect height", 1, height * (1 - y) + 1e-6) / height
    return {"left": x, "top": y, "right": max(0, 1 - x - w), "bottom": max(0, 1 - y - h)}


def build_timeline(paths, data, manifest, timings, settings, media) -> dict:
    if manifest["errors"] or manifest["unconfirmed"]:
        raise PipelineError("Fix missing/invalid clips and confirm their revision with --confirm-clips before editing.")
    if manifest["script_revision"] != data.script["script_revision"]:
        raise PipelineError("Clip manifest belongs to a different script revision.")
    fps = settings["video"]["fps"]
    boundaries, total = _timings(data, timings, fps)
    warnings = [*manifest["warnings"], *timings.get("warnings", [])]
    caption_aliases = {"bottom_safe_center": "bottom", "top_safe_center": "top", "middle_safe_center": "middle"}
    rows = data.edit["timeline"]
    fades = _fades(rows, boundaries, fps, settings["timeline"])
    scenes, audio_events, deficits = [], [], []
    for index, (scene, row, clip) in enumerate(zip(data.scenes, rows, manifest["clips"], strict=True)):
        sid = scene["scene_id"]
        if (clip["scene_id"], clip["path"]) != (sid, scene["clip_path"]):
            raise PipelineError(f"{sid}: clip manifest does not match the current approved scene.")
        before, after = fades[index]
        start, end = boundaries[index] - before, boundaries[index + 1] + fades[index + 1][1]
        incoming_kind = _transition(row.get("transition_in", settings["timeline"]["transition"]))
        placement = row.get("caption_placement")
        if isinstance(placement, str):
            placement = caption_aliases.get(placement, placement)
        built = {"scene_id": sid, "beat": scene["beat"], "start_frame": start, "end_frame": end,
                 "start_s": start / fps, "end_s": end / fps, "duration_s": (end - start) / fps,
                 "target_duration_s": scene["target_duration_s"],
                 "transition_in": incoming_kind if before + after else "cut",
                 "overlap_frames": before + after, "overlap_s": (before + after) / fps,
                 "caption_placement": placement, "highlight_keywords": row.get("highlight_keywords", []),
                 "narration_start_s": timings["scenes"][index].get("speech_start_s"),
                 "narration_end_s": timings["scenes"][index].get("speech_end_s")}
        try:
            built["segments"] = _fit(paths.root, row, clip, end - start, fps, settings["timeline"], media)
        except PipelineError as exc:
            deficits.append(str(exc))
            continue
        built["cover_overlay"] = _cover(paths.root, row, scene, built, warnings)
        request = row.get("cover_overlay")
        built["cover_expected"] = (
            isinstance(request, dict) and request.get("enabled") is not False
            or request is None and scene["beat"] in {"insight", "cta"} and bool(scene.get("cover_path"))
        )
        force_mute = data.production_mode == "audio_first" and scene.get("mute_generated_audio", True)
        audio_events.extend(_audio_events(paths.root, row, clip, built, settings["audio"], warnings,
                                          force_mute_source=force_mute))
        scenes.append(built)
    if deficits:
        raise PipelineError("\n".join(deficits))
    if data.production_mode == "audio_first":
        music_plan = data.edit.get("music", {}) or {}
        if music_plan.get("path"):
            music = _music(paths.root, music_plan, total / fps, warnings, settings["audio"])
            if music:
                warnings.append("MODE B master audio already contains its soundtrack; extra music layer was explicitly requested.")
        else:
            music = None
    else:
        music = _music(paths.root, data.edit.get("music", {}), total / fps, warnings, settings["audio"])
    timeline = {"schema_version": 1, "production_mode": data.production_mode,
                "script_revision": manifest["script_revision"], "fps": fps,
                "total_frames": total, "duration_s": total / fps, "narration_duration_s": timings["duration_s"],
                "scenes": scenes, "music": music,
                "audio_events": audio_events, "warnings": warnings, "crop_approved": data.edit.get("crop_approved") is True,
                "caption_safe_area": _caption_safe_rect(data.edit),
                "opening_frame": 0, "ending_frame": total - 1}
    validate_timeline(timeline)
    return timeline


def validate_timeline(timeline: dict) -> None:
    end = 0
    for row in timeline["scenes"]:
        start, stop, overlap = (row[key] for key in ("start_frame", "end_frame", "overlap_frames"))
        if start < 0 or overlap < 0 or end - start != overlap or stop <= end:
            raise PipelineError(f"{row['scene_id']}: discontinuous or invalid transition frame range.")
        if end and overlap >= end:
            raise PipelineError(f"{row['scene_id']}: transition is longer than preceding footage.")
        if sum(segment["frames"] for segment in row["segments"]) != stop - start:
            raise PipelineError(f"{row['scene_id']}: source segments do not cover scene frames.")
        end = stop
    if end != timeline["total_frames"] or not math.isclose(end / timeline["fps"], timeline["duration_s"], abs_tol=1e-6):
        raise PipelineError("Timeline total duration does not match last frame.")
