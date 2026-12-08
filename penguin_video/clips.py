"""Inspect canonical Muse clips in script order and bind import provenance to bytes."""

import re

from .io_utils import PipelineError, read_json, sha256, write_json
from .paths import EpisodePaths, relative, resolve_repo


def clip_files(paths: EpisodePaths) -> list:
    return sorted((path for path in paths.clips.iterdir() if path.is_file() and not path.name.startswith(".")),
                  key=lambda path: path.name.casefold()) if paths.clips.is_dir() else []


def inspect_clips(paths: EpisodePaths, data, media, *, confirm: bool = False) -> dict:
    manifest_path = paths.working("clip_manifest.json")
    previous = read_json(manifest_path) if manifest_path.is_file() else {}
    old_rows = previous.get("clips", []) if isinstance(previous, dict) else []
    revision = data.script["script_revision"]
    rows, warnings, errors, unconfirmed = [], [], [], []
    expected = {f"{scene['scene_id']}.mp4" for scene in data.scenes}
    seen = {}
    for path in clip_files(paths):
        if path.name not in expected:
            warnings.append(f"Unexpected clip or filename: {path.name}. Use the exact names in the storyboard.")
        if match := re.match(r"(scene_\d+)(?!\d)", path.name, re.IGNORECASE):
            seen.setdefault(match[1].lower(), []).append(path.name)
    for scene_id, names in seen.items():
        if len(names) > 1:
            errors.append(f"Duplicate takes for {scene_id}: {', '.join(names)}. Move noncanonical takes outside clips/.")
    for scene in data.scenes:
        sid, value = scene["scene_id"], scene["clip_path"]
        path = resolve_repo(paths.root, value, paths.clips)
        try:
            if not path.is_file():
                raise PipelineError(f"Missing {value}; generate this shot in Muse and import it.")
            info = media.probe(path)
            video, audio = info["video"], info["audio"]
            if not video or not all(video[key] > 0 for key in ("duration_s", "width", "height", "fps")):
                raise PipelineError(f"Unusable video stream in {value}")
            if abs(video["aspect_ratio"] - 9 / 16) > 0.04:
                warnings.append(f"{sid}: unexpected displayed aspect ratio ({video['aspect_ratio']:.3f}); inspect framing.")
            vfr = media.ffmpeg(["-v", "info", "-xerror", "-i", path, "-map", "0:V:0", "-vf", "vfrdet", "-an", "-f", "null", "-"])
            match = re.search(r"VFR:(\d+(?:\.\d+)?)\s*\((\d+)/(\d+)\)", vfr.stderr)
            variable = int(match[2]) > 0 if match else video["variable_fps_suspected"]
            if variable:
                warnings.append(f"{sid}: variable frame timing detected; render will normalize frame rate.")
            audio_usable = bool(audio and audio["duration_s"] > 0 and audio["sample_rate"] and audio["channels"] and audio["codec"])
            if audio_usable:
                try:
                    media.decode(path, video=False)
                except PipelineError:
                    audio_usable = False
            if audio and not audio_usable:
                warnings.append(f"{sid}: original audio is unusable and will be muted.")
            frame = paths.working(f"previews/clips/{sid}.png")
            media.frame(path, frame, video["duration_s"] / 2)
            checksum = sha256(path)
            prior = next((row for row in old_rows if isinstance(row, dict) and
                          (row.get("scene_id"), row.get("path"), row.get("script_revision"), row.get("sha256")) ==
                          (sid, value, revision, checksum)), {})
            review = prior.get("review_status", "REVIEW_REQUIRED")
            confirmed = confirm or bool(prior.get("provenance_confirmed"))
            if not confirmed:
                unconfirmed.append(sid)
            if str(review).upper() in {"REJECTED", "FAIL"}:
                errors.append(f"{sid}: visual review rejected this take; provide an approved replacement.")
            rows.append({
                "scene_id": sid, "filename": path.name, "path": value, "sha256": checksum, "script_revision": revision,
                "duration_s": video["duration_s"], "video": video, "audio": audio, "audio_available": bool(audio),
                "audio_usable": audio_usable, "variable_fps": variable, "preview": relative(paths.root, frame),
                "review_status": review, "provenance_confirmed": confirmed,
            })
        except (PipelineError, OSError) as exc:
            errors.append(f"{sid}: {exc}")
    if len({(row["video"]["display_width"], row["video"]["display_height"]) for row in rows}) > 1:
        warnings.append("Source clips have inconsistent displayed resolutions.")
    report = {"schema_version": 1, "script_revision": revision, "clips": rows, "warnings": warnings,
              "errors": errors, "unconfirmed": unconfirmed}
    write_json(manifest_path, report)
    return report
