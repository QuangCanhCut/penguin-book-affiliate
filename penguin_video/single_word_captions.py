"""Single-word dynamic TikTok ASS caption generator and exclusivity validator."""

from __future__ import annotations

import math
import re
from pathlib import Path
from typing import Any

from PIL import ImageFont

from .io_utils import PipelineError, write_text

_EDGE_PUNCT = ".,;:!?…\"'“”‘’()[]{}«»—–-*"
_SOFT_PUNCT_KEEP = ""  # Strip outer punctuation for clean single-word TikTok popups


def _ass_color(value: str, alpha_hex: str = "00") -> str:
    rgb = value.removeprefix("#")
    if len(rgb) != 6:
        raise PipelineError(f"Invalid hex color: {value!r}")
    red, green, blue = rgb[:2], rgb[2:4], rgb[4:6]
    return f"&H{alpha_hex.upper()}{blue.upper()}{green.upper()}{red.upper()}"


def _ass_escape(text: str) -> str:
    return text.replace("\\", "\\\u200c").replace("{", r"\{").replace("}", r"\}")


def _ass_timestamp_cs(cs: int) -> str:
    total_s, frac = divmod(max(0, cs), 100)
    rest, second = divmod(total_s, 60)
    hour, minute = divmod(rest, 60)
    return f"{hour:01d}:{minute:02d}:{second:02d}.{frac:02d}"


def _parse_ass_time(value: str) -> float:
    match = re.fullmatch(r"(\d+):(\d\d):(\d\d)\.(\d{2})", value.strip())
    if not match:
        raise PipelineError(f"Invalid ASS timestamp: {value!r}")
    hour, minute, second, cs = (int(p) for p in match.groups())
    return hour * 3600 + minute * 60 + second + cs / 100.0


def _clean_word_token(raw: str) -> str:
    token = raw.strip().strip(_EDGE_PUNCT).strip()
    return token


def normalize_word_timestamps(raw_words: list[dict], duration_s: float) -> list[dict]:
    """Normalize ASR word entries into strictly non-overlapping single-word events."""
    if duration_s <= 0 or not math.isfinite(duration_s):
        raise PipelineError(f"Invalid audio duration: {duration_s}")

    # Expand any accidentally merged multi-word token proportionally across its own span.
    expanded: list[dict] = []
    for item in raw_words:
        raw_text = str(item.get("word") or item.get("text") or "").strip()
        start_s = float(item["start_s"])
        end_s = float(item["end_s"])
        if not raw_text or end_s <= start_s:
            continue
        parts = [p for p in (_clean_word_token(tok) for tok in raw_text.split()) if p]
        if not parts:
            continue
        if len(parts) == 1:
            expanded.append({
                "word": parts[0],
                "start_s": start_s,
                "end_s": end_s,
                "probability": item.get("probability"),
            })
        else:
            total_chars = sum(len(p) for p in parts)
            span = end_s - start_s
            pos = start_s
            for idx, part in enumerate(parts):
                share = span * (len(part) / total_chars)
                part_end = end_s if idx == len(parts) - 1 else pos + share
                expanded.append({
                    "word": part,
                    "start_s": pos,
                    "end_s": part_end,
                    "probability": item.get("probability"),
                })
                pos = part_end

    # Quantize to centiseconds (libass resolution) and enforce zero overlap.
    max_cs = max(1, round(duration_s * 100))
    normalized: list[dict] = []
    for item in expanded:
        start_cs = max(0, min(max_cs - 2, round(item["start_s"] * 100)))
        end_cs = max(start_cs + 2, min(max_cs, round(item["end_s"] * 100)))
        if normalized:
            prev = normalized[-1]
            if start_cs < prev["end_cs"]:
                if start_cs - prev["start_cs"] >= 4:
                    prev["end_cs"] = start_cs
                    prev["end_s"] = round(start_cs / 100.0, 2)
                else:
                    start_cs = prev["end_cs"]
                    end_cs = max(start_cs + 2, end_cs)
            if start_cs >= max_cs or end_cs <= start_cs:
                continue
        entry: dict[str, Any] = {
            "index": len(normalized) + 1,
            "word": item["word"],
            "start_s": round(start_cs / 100.0, 2),
            "end_s": round(min(max_cs, end_cs) / 100.0, 2),
            "start_cs": start_cs,
            "end_cs": min(max_cs, end_cs),
        }
        if item.get("probability") is not None:
            entry["probability"] = round(float(item["probability"]), 4)
        normalized.append(entry)

    # Re-index cleanly without leaking internal centisecond fields if callers strip them later.
    for idx, row in enumerate(normalized, 1):
        row["index"] = idx
    return normalized


def choose_font_size(
    word: str,
    font_path: Path,
    max_width: float,
    *,
    base_size: int = 94,
    min_size: int = 80,
    max_size: int = 100,
) -> int:
    """Pick a balanced font size in [min_size, max_size] for the word length and safe width."""
    length = len(word)
    if length <= 3:
        target = min(max_size, base_size + 6)
    elif length <= 6:
        target = base_size
    elif length <= 9:
        target = max(min_size, base_size - 6)
    else:
        target = min_size

    size = target
    while size > min_size:
        font = ImageFont.truetype(str(font_path), size)
        if font.getlength(word) <= max_width:
            break
        size -= 2
    # Safety check if an unusually long token still exceeds max_width at min_size.
    while size > 56:
        font = ImageFont.truetype(str(font_path), size)
        if font.getlength(word) <= max_width:
            break
        size -= 2
    return size


def build_single_word_ass(
    words: list[dict],
    *,
    font_path: Path,
    width: int = 1080,
    height: int = 1920,
    y_ratio: float = 0.445,
    primary_color: str = "#FAF7F2",
    outline_color: str = "#242026",
    shadow_color: str = "#1A171C",
    outline: float = 2.2,
    shadow: float = 3.0,
    blur: float = 0.8,
    base_size: int = 94,
    min_size: int = 80,
    max_size: int = 100,
) -> str:
    """Generate ASS script displaying strictly 1 animated word at a time."""
    probe_font = ImageFont.truetype(str(font_path), 32)
    family, _ = probe_font.getname()
    safe_margin_x = round(width * 0.14)
    max_width = width - safe_margin_x * 2
    center_x = width // 2
    center_y = round(height * y_ratio)

    header = (
        "[Script Info]\n"
        "ScriptType: v4.00+\n"
        "WrapStyle: 2\n"
        "ScaledBorderAndShadow: yes\n"
        f"PlayResX: {width}\n"
        f"PlayResY: {height}\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
        "Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Default,{family},{base_size},{_ass_color(primary_color)},{_ass_color(primary_color)},"
        f"{_ass_color(outline_color)},{_ass_color(shadow_color, '55')},"
        f"0,0,0,0,100,100,0,0,1,{outline},{shadow},5,{safe_margin_x},{safe_margin_x},0,1\n\n"
        "[Events]\n"
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )

    lines = [header.rstrip("\n")]
    for item in words:
        word = str(item["word"]).strip()
        if not word:
            continue
        start_cs = int(item.get("start_cs", round(float(item["start_s"]) * 100)))
        end_cs = int(item.get("end_cs", round(float(item["end_s"]) * 100)))
        if end_cs <= start_cs:
            continue
        dur_ms = (end_cs - start_cs) * 10
        anim_ms = min(85, max(35, round(dur_ms * 0.45)))
        fade_ms = min(35, anim_ms // 2)
        font_size = choose_font_size(
            word, font_path, max_width, base_size=base_size, min_size=min_size, max_size=max_size
        )
        tags = (
            rf"{{\an5\pos({center_x},{center_y})\fs{font_size}\blur{blur}"
            rf"\fad({fade_ms},0)\fscx94\fscy94\t(0,{anim_ms},0.5,\fscx100\fscy100)}}"
        )
        lines.append(
            f"Dialogue: 0,{_ass_timestamp_cs(start_cs)},{_ass_timestamp_cs(end_cs)},"
            f"Default,,0,0,0,,{tags}{_ass_escape(word)}"
        )

    return "\n".join(lines) + "\n"


def write_single_word_ass(path: Path, ass_content: str) -> None:
    write_text(path, ass_content)


def verify_single_word_exclusivity(ass_path: Path, duration_s: float) -> dict:
    """Verify strictly <= 1 word visible at any moment, zero overlaps, and valid bounds."""
    content = ass_path.read_text(encoding="utf-8-sig")
    cursor = 0.0
    events: list[dict] = []
    for line_no, line in enumerate(content.splitlines(), 1):
        if not line.startswith("Dialogue:"):
            continue
        fields = line.split(",", 9)
        if len(fields) != 10:
            raise PipelineError(f"Malformed ASS Dialogue line {line_no}")
        start_s = _parse_ass_time(fields[1])
        end_s = _parse_ass_time(fields[2])
        visible_text = re.sub(r"\{[^}]*\}", "", fields[9]).strip()
        if not visible_text:
            raise PipelineError(f"Empty caption text at ASS line {line_no}")
        if len(visible_text.split()) != 1:
            raise PipelineError(f"Expected strictly 1 word per cue at line {line_no}, got {visible_text!r}")
        if start_s < cursor - 1e-6:
            raise PipelineError(
                f"Overlapping single-word captions at {visible_text!r}: {start_s:.2f}s < previous end {cursor:.2f}s"
            )
        if end_s <= start_s or end_s > duration_s + 0.03:
            raise PipelineError(f"Out-of-bounds caption timing for {visible_text!r}: {start_s:.2f}->{end_s:.2f}s")
        events.append({"word": visible_text, "start_s": start_s, "end_s": end_s})
        cursor = end_s
    return {"event_count": len(events), "all_single_word": True, "zero_overlaps": True}
