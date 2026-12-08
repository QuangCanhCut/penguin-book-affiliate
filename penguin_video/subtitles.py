"""Build UTF-8 Vietnamese SRT and styled ASS from measured speech timing."""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import unicodedata
from pathlib import Path
from typing import Any

from PIL import ImageFont

from .config import Settings
from .io_utils import PipelineError, write_text
from .models import EpisodeData
from .paths import EpisodePaths, resolve_repo


FONT_SAMPLES = "ăâđêôơưĂÂĐÊÔƠƯắặấậếệốộớợứựễỹờỒỵ"
FONT_EXTENSIONS = {".ttf", ".otf", ".ttc"}
WORDS = re.compile(r"\w+(?:[\u0300-\u036f]+\w*)*")
PHRASE_END = re.compile(r"[,;:.!?…][\"'”’)]*$")
CONNECTORS = {"và", "của", "nhưng", "với", "là", "mà", "để", "từ", "ở"}


def _font_key(value: str) -> str:
    return "".join(character for character in value.casefold() if character.isalnum())


def _font_candidates(family: str, directories: list[Path]) -> list[Path]:
    key = _font_key(family)
    candidates = []
    for directory in directories:
        if directory.is_dir():
            for file in directory.iterdir():
                if file.is_file() and file.suffix.lower() in FONT_EXTENSIONS and _font_key(file.stem).startswith(key):
                    candidates.append(file)
    fontconfig = shutil.which("fc-match")
    if fontconfig:
        try:
            result = subprocess.run([fontconfig, "-f", "%{file}", family], check=True, capture_output=True,
                                    encoding="utf-8", timeout=8)
            if result.stdout.strip():
                candidates.append(Path(result.stdout.strip()))
        except (OSError, subprocess.SubprocessError, UnicodeError):
            pass
    return candidates


def _supports_vietnamese(font: Any) -> bool:
    def glyph(character: str) -> tuple:
        mask = font.getmask(character)
        return mask.size, bytes(mask)

    missing = glyph("\u0378")
    return all(glyph(character) != missing and font.getmask(character).getbbox() for character in FONT_SAMPLES)


def find_font(settings: Settings, root: Path) -> Path | None:
    """Find and verify the configured family, with desktop fallbacks for Arial."""
    options = settings["subtitles"]
    requested = options["font"]
    font_dir = resolve_repo(root, options.get("font_dir") or "assets/fonts")
    directories = [font_dir, Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts",
                   Path("/System/Library/Fonts/Supplemental"), Path("/Library/Fonts")]
    if local_app := os.environ.get("LOCALAPPDATA"):
        directories.append(Path(local_app) / "Microsoft/Windows/Fonts")
    families = [requested]
    if _font_key(requested) == "arial":
        families.extend(("Liberation Sans", "Noto Sans", "DejaVu Sans"))
    for family in families:
        candidates = _font_candidates(family, directories)
        # Repository fonts may have descriptive filenames unrelated to their family metadata.
        if font_dir.is_dir():
            candidates.extend(sorted(file for file in font_dir.iterdir() if file.suffix.lower() in FONT_EXTENSIONS))
        matches = []
        for path in dict.fromkeys(candidates):
            try:
                font = ImageFont.truetype(str(path), 32)
                name, style = font.getname()
                if _font_key(name) == _font_key(family) and _supports_vietnamese(font):
                    matches.append((style.casefold() not in {"regular", "normal", "book"}, path))
            except OSError:
                continue
        if matches:
            return min(matches, key=lambda match: match[0])[1]
    return None


def _pieces(text: str, boundaries: list[dict]) -> list[dict]:
    """Map timed spans back to the exact approved text, including punctuation."""
    words = list(WORDS.finditer(text))
    wanted = [unicodedata.normalize("NFC", word.group()).casefold() for word in words]
    matched = []
    cursor = 0
    for boundary in boundaries:
        spoken = WORDS.findall(unicodedata.normalize("NFC", boundary["text"]).casefold())
        if not spoken:
            continue
        if wanted[cursor:cursor + len(spoken)] != spoken:
            return []
        matched.append((cursor, boundary))
        cursor += len(spoken)
    if not matched or cursor != len(words):
        return []

    # Keep leading quotes and brackets with the next word when a line or cue breaks.
    split_at = [0]
    for word_index, _ in matched[1:]:
        start = words[word_index].start()
        while start and text[start - 1] in "“‘([{«":
            start -= 1
        split_at.append(start)
    split_at.append(len(text))
    return [{"text": text[split_at[index]:split_at[index + 1]], "start_s": boundary["start_s"],
             "end_s": boundary["end_s"]} for index, (_, boundary) in enumerate(matched)]


def _wrap(text: str, font: Any, max_chars: int, max_width: float) -> list[str]:
    words = text.split()
    lines = []
    while words:
        count = 1
        while count < len(words):
            candidate = " ".join(words[:count + 1])
            if len(candidate) > max_chars or font.getlength(candidate) > max_width:
                break
            count += 1
        if count < len(words) and count > 2:
            if words[count - 1].casefold() in CONNECTORS or words[count - 1] in {"–", "—", "-"}:
                count -= 1
        lines.append(" ".join(words[:count]))
        words = words[count:]
    return lines


def _group(pieces: list[dict], font: Any, options: dict, max_width: float) -> list[dict]:
    groups = []
    current = None
    for piece in pieces:
        if current is not None:
            combined = current["text"] + piece["text"]
            wraps = _wrap(combined, font, options["max_chars"], max_width)
            phrase_end = (PHRASE_END.search(current["text"].rstrip()) and
                          current["end_s"] - current["start_s"] >= 0.65 and len(current["text"].strip()) >= 10)
            if ((len(wraps) > options["max_lines"] or phrase_end)
                    and piece["start_s"] - current["start_s"] >= 0.02):
                groups.append(current)
                current = None
        if current is None:
            current = dict(piece)
        else:
            current["text"] += piece["text"]
            current["end_s"] = max(current["end_s"], piece["end_s"])
    if current is not None:
        groups.append(current)
    return groups


def _color(value: str) -> str:
    rgb = value.removeprefix("#")
    red, green, blue = rgb[:2], rgb[2:4], rgb[4:6]
    return f"&H00{blue.upper()}{green.upper()}{red.upper()}"


def _ass_text(text: str) -> str:
    # Break literal backslash control sequences while retaining their printable appearance.
    return text.replace("\\", "\\\u200c").replace("{", r"\{").replace("}", r"\}")


def _highlight(lines: list[str], keywords: list[str], options: dict) -> str:
    words = sorted({unicodedata.normalize("NFC", keyword.strip()) for keyword in keywords
                    if isinstance(keyword, str) and keyword.strip()},
                   key=lambda phrase: (-len(phrase), phrase.casefold()))
    if not words:
        return r"\N".join(_ass_text(line) for line in lines)
    pattern = re.compile(r"(?<!\w)(?:" + "|".join(re.escape(word) for word in words) + r")(?!\w)", re.IGNORECASE)
    maximum = 2
    normalized_lines = [unicodedata.normalize("NFC", line) for line in lines]
    word_count = sum(len(WORDS.findall(line)) for line in normalized_lines)
    remaining_words = max(1, word_count // 3) if word_count > 1 else 0
    rendered = []
    for line in normalized_lines:
        parts = []
        cursor = 0
        for match in pattern.finditer(line):
            if maximum <= 0:
                break
            matched_words = len(WORDS.findall(match.group()))
            if not 0 < matched_words <= remaining_words:
                continue
            parts.append(_ass_text(line[cursor:match.start()]))
            parts.append(r"{\1c" + _color(options["highlight_color"]) + "&}" + _ass_text(match.group())
                         + r"{\1c" + _color(options["primary_color"]) + "&}")
            cursor = match.end()
            maximum -= 1
            remaining_words -= matched_words
        parts.append(_ass_text(line[cursor:]))
        rendered.append("".join(parts))
    return r"\N".join(rendered)


def _position(scene: dict, bounds: tuple, lines: list[str], font: Any,
              width: int, height: int, options: dict) -> str:
    left, top, right, bottom = bounds
    place = scene.get("caption_placement") or {}
    if isinstance(place, str):
        place = {"position": place}
    if not isinstance(place, dict):
        raise PipelineError(f"{scene['scene_id']}: caption_placement must be an object or position name")
    position = place.get("position", "bottom")
    if position not in {"top", "middle", "bottom"}:
        raise PipelineError(f"{scene['scene_id']}: caption position must be top, middle or bottom")
    alignment = {"top": 8, "middle": 5, "bottom": 2}[position]
    x = (left + right) / 2
    y = {"top": top, "middle": (top + bottom) / 2, "bottom": bottom}[position]
    if "x" in place or "y" in place:
        values = [place.get(key) for key in ("x", "y")]
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= 1 for value in values):
            raise PipelineError(f"{scene['scene_id']}: caption x and y must both be normalized coordinates")
        x, y = values[0] * width, values[1] * height
    edge = options["outline"] + options["shadow"] + 2
    half_line = max(font.getlength(line) for line in lines) / 2 + edge
    box_height = sum(font.getmetrics()) * len(lines) + edge
    if left + half_line <= right - half_line:
        x = min(max(x, left + half_line), right - half_line)
    else:
        x = (left + right) / 2
    y_min, y_max = {"top": (top + edge, bottom - box_height),
                    "middle": (top + box_height / 2, bottom - box_height / 2),
                    "bottom": (top + box_height, bottom - edge)}[position]
    y = min(max(y, y_min), y_max) if y_min <= y_max else (top + bottom) / 2
    return rf"{{\an{alignment}\pos({round(x)},{round(y)})}}"


def validate_subtitle_timing(cues: list[dict], duration_s: float) -> None:
    """Reject negative, empty, overlapping or out-of-range cues."""
    cursor = 0.0
    for cue in cues:
        start, end = cue["start_s"], cue["end_s"]
        if not math.isfinite(start) or not math.isfinite(end) or not cursor <= start < end <= duration_s:
            raise PipelineError(f"Invalid subtitle timing at {cue.get('scene_id', '?')}: {start:.3f}–{end:.3f}s")
        cursor = end


def _timestamp(seconds: float, units: int, separator: str, hour_width: int = 1) -> str:
    units_total = math.floor(seconds * units + 1e-8)
    full_seconds, fraction = divmod(units_total, units)
    rest, second = divmod(full_seconds, 60)
    hour, minute = divmod(rest, 60)
    digits = 3 if units == 1000 else 2
    return f"{hour:0{hour_width}d}:{minute:02d}:{second:02d}{separator}{fraction:0{digits}d}"


def _ass_header(family: str, options: dict, width: int, height: int) -> str:
    name = family.replace(",", " ").replace("\n", " ").replace("\r", " ")
    primary = _color(options["primary_color"])
    outline = _color(options["outline_color"])
    return (
        "[Script Info]\nScriptType: v4.00+\nWrapStyle: 2\nScaledBorderAndShadow: yes\n"
        f"PlayResX: {width}\nPlayResY: {height}\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, "
        "MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{name},{options['font_size']},{primary},{primary},{outline},&H80000000,"
        f"0,0,0,0,100,100,0,0,1,{options['outline']},{options['shadow']},2,0,0,0,1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )


def generate_subtitles(paths: EpisodePaths, data: EpisodeData, timeline: dict,
                       timings: dict, settings: Settings) -> dict:
    """Create portable and styled captions and return a structured readability report."""
    options = settings["subtitles"]
    font_path = find_font(settings, paths.root)
    if font_path is None:
        raise PipelineError(f"No Vietnamese-compatible subtitle font found for {options['font']!r}. "
                            "Set subtitles.font or add an approved font under assets/fonts.")
    font = ImageFont.truetype(str(font_path), round(options["font_size"]))
    family = font.getname()[0]
    width, height = settings["video"]["width"], settings["video"]["height"]
    planned = timeline.get("caption_safe_area") or {}
    safe = {key: max(value, planned.get(key, 0)) for key, value in options["safe_area"].items()}
    left, top, right, bottom = bounds = (width * safe["left"], height * safe["top"],
                                         width * (1 - safe["right"]), height * (1 - safe["bottom"]))
    max_width = right - left - 2 * (options["outline"] + options["shadow"] + 2)
    if max_width <= 0 or bottom <= top:
        raise PipelineError("Caption safe area is too small for the configured font and outline")
    visuals = {scene["scene_id"]: scene for scene in timeline["scenes"]}
    measured = {scene["scene_id"]: scene for scene in timings["scenes"]}
    duration = timeline["duration_s"]
    warnings = []
    if _font_key(family) != _font_key(options["font"]):
        warnings.append(f"Using Vietnamese-compatible font {family} in place of {options['font']}")

    if timeline.get("production_mode") == "audio_first":
        return _generate_audio_first_subtitles(
            paths, data, timeline, timings, options, font, family, font_path.name, width, height, bounds, max_width, warnings
        )

    cues = []
    for scene in data.scenes:
        text = scene["narration"]
        if not text.strip():
            continue
        scene_id = scene["scene_id"]
        timing, visual = measured.get(scene_id), visuals.get(scene_id)
        if not timing or not visual or timing.get("text") != text:
            raise PipelineError(f"{scene_id}: narration timing and approved text are missing or out of sync")
        start, end = timing["speech_start_s"], timing["speech_end_s"]
        if start is None or end is None or not 0 <= start < end <= timings["duration_s"] + 0.001:
            raise PipelineError(f"{scene_id}: invalid measured speech window")
        pieces = _pieces(text, timing.get("boundaries", []))
        if not pieces:
            warnings.append(f"{scene_id}: scene-level caption only, verify speech sync by listening")
            pieces = [{"text": text, "start_s": start, "end_s": end}]
        groups = _group(pieces, font, options, max_width)
        for index, group in enumerate(groups):
            end_limit = min(duration, timing["end_s"], groups[index + 1]["start_s"] if index + 1 < len(groups) else duration)
            cue_end = min(end_limit, max(group["end_s"] + 0.13, group["start_s"] + 0.7))
            lines = _wrap(group["text"], font, options["max_chars"], max_width)
            if not lines or cue_end - group["start_s"] < 0.01:
                raise PipelineError(f"{scene_id}: measured window is too short for a subtitle cue")
            if len(lines) > options["max_lines"] or any(len(line) > options["max_chars"] or font.getlength(line) > max_width for line in lines):
                warnings.append(f"{scene_id}: caption exceeds the preferred line count or width; add measured phrase boundaries or adjust the layout")
            if len(" ".join(lines)) / (cue_end - group["start_s"]) > options.get("max_chars_per_s", 24):
                warnings.append(f"{scene_id}: fast caption, review readability with the narration")
            cues.append({"scene_id": scene_id, "start_s": group["start_s"], "end_s": cue_end, "lines": lines,
                         "ass": _position(visual, bounds, lines, font, width, height, options)
                         + _highlight(lines, visual.get("highlight_keywords") or [], options)})

    validate_subtitle_timing(cues, duration)
    paths.subtitles.mkdir(parents=True, exist_ok=True)
    srt = []
    ass = [_ass_header(family, options, width, height).rstrip("\n")]
    for index, cue in enumerate(cues, 1):
        start, end = cue["start_s"], cue["end_s"]
        srt.extend([str(index), f"{_timestamp(start, 1000, ',', 2)} --> {_timestamp(end, 1000, ',', 2)}", *cue["lines"], ""])
        ass.append(f"Dialogue: 0,{_timestamp(start, 100, '.')},{_timestamp(end, 100, '.')},Default,,0,0,0,,{cue['ass']}")
    write_text(paths.subtitles / "subtitles.srt", "\n".join(srt) + "\n")
    write_text(paths.subtitles / "subtitles.ass", "\n".join(ass) + "\n")
    return {"cue_count": len(cues), "cues": cues, "font": family, "font_file": font_path.name,
            "warnings": list(dict.fromkeys(warnings))}


def _scene_for_time(scenes: list[dict], time_s: float) -> dict:
    for scene in scenes:
        if scene["start_s"] <= time_s <= scene["end_s"]:
            return scene
    return min(scenes, key=lambda scene: min(abs(scene["start_s"] - time_s), abs(scene["end_s"] - time_s)))


def _generate_audio_first_subtitles(
    paths: EpisodePaths,
    data: EpisodeData,
    timeline: dict,
    timings: dict,
    options: dict,
    font: Any,
    family: str,
    font_file: str,
    width: int,
    height: int,
    bounds: tuple,
    max_width: float,
    warnings: list[str],
) -> dict:
    duration = timeline["duration_s"]
    visuals = timeline["scenes"]
    raw_cues = list(timings.get("transcript_cues") or [])
    if not raw_cues:
        for scene in data.scenes:
            text = scene.get("narration", "").strip()
            if not text:
                continue
            t = next((row for row in timings.get("scenes", []) if row["scene_id"] == scene["scene_id"]), None)
            if t and t.get("speech_start_s") is not None and t.get("speech_end_s") is not None:
                raw_cues.append({
                    "start_s": t["speech_start_s"],
                    "end_s": t["speech_end_s"],
                    "text": text,
                    "boundaries": t.get("boundaries", []),
                })

    cues = []
    for cue_index, item in enumerate(raw_cues):
        text = str(item.get("text", "")).strip()
        if not text:
            continue
        start = max(0.0, float(item["start_s"]))
        end = min(duration, float(item["end_s"]))
        if end <= start:
            continue
        next_start = min(duration, float(raw_cues[cue_index + 1]["start_s"])) if cue_index + 1 < len(raw_cues) else duration
        visual = _scene_for_time(visuals, (start + end) / 2)
        pieces = _pieces(text, item.get("boundaries", []))
        if not pieces:
            pieces = [{"text": text, "start_s": start, "end_s": end}]
        groups = _group(pieces, font, options, max_width)
        for g_idx, group in enumerate(groups):
            end_limit = min(duration, next_start, groups[g_idx + 1]["start_s"] if g_idx + 1 < len(groups) else min(duration, end + 0.15, next_start))
            cue_start = max(group["start_s"], cues[-1]["end_s"] if cues else 0.0)
            if end_limit - cue_start < 0.01:
                continue
            cue_end = min(end_limit, max(group["end_s"] + 0.13, cue_start + 0.7))
            lines = _wrap(group["text"], font, options["max_chars"], max_width)
            if not lines:
                continue
            if len(lines) > options["max_lines"] or any(len(line) > options["max_chars"] or font.getlength(line) > max_width for line in lines):
                warnings.append(f"{visual['scene_id']}: caption exceeds preferred line count or width")
            if len(" ".join(lines)) / max(0.05, cue_end - cue_start) > options.get("max_chars_per_s", 24):
                warnings.append(f"{visual['scene_id']}: fast caption, review readability with master audio")
            cues.append({
                "scene_id": visual["scene_id"],
                "start_s": cue_start,
                "end_s": cue_end,
                "lines": lines,
                "ass": _position(visual, bounds, lines, font, width, height, options)
                + _highlight(lines, visual.get("highlight_keywords") or [], options),
            })

    validate_subtitle_timing(cues, duration)
    paths.subtitles.mkdir(parents=True, exist_ok=True)
    srt = []
    ass = [_ass_header(family, options, width, height).rstrip("\n")]
    for index, cue in enumerate(cues, 1):
        start, end = cue["start_s"], cue["end_s"]
        srt.extend([str(index), f"{_timestamp(start, 1000, ',', 2)} --> {_timestamp(end, 1000, ',', 2)}", *cue["lines"], ""])
        ass.append(f"Dialogue: 0,{_timestamp(start, 100, '.')},{_timestamp(end, 100, '.')},Default,,0,0,0,,{cue['ass']}")
    if not cues:
        warnings.append("Audio-first episode has 0 timed speech cues; rendering without burned-in captions.")
    write_text(paths.subtitles / "subtitles.srt", ("\n".join(srt) + "\n") if srt else "")
    write_text(paths.subtitles / "subtitles.ass", "\n".join(ass) + "\n")
    return {"cue_count": len(cues), "cues": cues, "font": family, "font_file": font_file,
            "warnings": list(dict.fromkeys(warnings))}
