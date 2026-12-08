"""Small synthetic assets shared by contract and pipeline tests."""

import sys
from pathlib import Path

import pytest
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from penguin_video.config import load_settings
from penguin_video.io_utils import write_json
from penguin_video.media_utils import Media
from penguin_video.paths import EpisodePaths, relative

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def tools():
    media = Media(load_settings(ROOT), ROOT)
    if not all(media.executables.values()):
        pytest.skip("The FFmpeg/FFprobe synthetic smoke test needs both executables")
    if not all(media.features()["encoders"].values()) or not all(media.features()["filters"].values()):
        pytest.skip("FFmpeg build lacks one or more required media features")
    return media


@pytest.fixture
def plan(tmp_path):
    root = tmp_path / "Dự án có dấu"
    paths = EpisodePaths(root, "sach-thu", "episode_001")
    for folder in (paths.directory, paths.audio, paths.clips, root / "output_videos", root / "input_books",
                   root / "assets/character", root / "assets/backgrounds", root / "assets/music", root / "assets/sfx"):
        folder.mkdir(parents=True, exist_ok=True)
    background = root / "assets/backgrounds/01_ban_hoc_dem.webp"
    character = root / "assets/character/01_biểu cảm.png"
    cover = root / "input_books/Bìa tổng hợp.png"
    Image.new("RGB", (90, 160), "#2d5186").save(background)
    Image.new("RGBA", (90, 160), (10, 45, 150, 140)).save(character)
    Image.new("RGB", (62, 91), "#e3314b").save(cover)
    scenes = []
    for index, (beat, narration) in enumerate(
        (("hook", "Mình thử đọc chậm."), ("insight", "Cậu nhớ điều gì?")), 1
    ):
        sid = f"scene_{index:02d}"
        scenes.append({
            "scene_id": sid, "beat": beat, "target_duration_s": 25, "narration": narration, "pause_ms": 0,
            "delivery": "nhẹ", "evidence_ids": ["E01"], "background_id": "BG01",
            "background_path": relative(root, background), "character_id": "CH01",
            "character_path": relative(root, character), "cover_path": relative(root, cover) if index == 2 else None,
            "shot": "wide", "action": "test action", "camera": "fixed", "lighting": "warm", "continuity": "same tone",
            "beak_motion": False, "prompt_en": "Synthetic fixture", "instructions_vi": "Dữ liệu tổng hợp",
            "sfx_suggestions": [], "clip_path": relative(root, paths.clips / f"{sid}.mp4"),
        })
    script = {
        "schema_version": 1, "script_revision": 1, "episode_id": paths.episode, "topic": "Kiểm thử",
        "book": {"title": "Sách tổng hợp", "author": None, "edition": None, "source_scope": "synthetic fixture only"},
        "evidence": [{"id": "E01", "source": "synthetic test", "source_type": "original", "locator": "fixture", "paraphrase": "test"}],
        "full_narration": " ".join(scene["narration"] for scene in scenes), "target_duration_s": 50,
        "timing_status": "estimated", "muse_clip_duration_s": None, "reference_mode": "unknown", "scenes": scenes,
    }
    write_json(paths.working("script.json"), script)
    write_json(paths.working("production_state.json"), {
        "schema_version": 1, "book_slug": paths.book, "episode_id": paths.episode, "mode": "quality",
        "status": "awaiting_muse_clips", "script_revision": 1, "approved_script_revision": 1,
        "approved_prompt_revision": 1, "expected_clips": ["scene_01", "scene_02"], "received_clips": [],
        "blockers": [], "final_path": None, "updated_at": "2026-12-08T00:00:00Z",
    })
    rows = [{"scene_id": scene["scene_id"], "clip_path": scene["clip_path"], "transition_in": "hard_cut",
             "source_in_s": 0, "source_out_s": None, "speed": 1, "caption_placement": "bottom_safe_center"}
            for scene in scenes]
    rows[1].update(transition_in="crossfade", overlap_s=0.3, highlight_keywords=["điều gì"],
                   cover_overlay={"start_offset_s": 0.4, "duration_s": 1.1, "placement": "top_right_safe"},
                   sfx_path="assets/sfx/lật trang.mp3.mp3", sfx_gain=0.1)
    write_json(paths.working("edit_plan.json"), {
        "schema_version": 1, "script_revision": 1, "timing_status": "estimated",
        "voice": {"provider": "external", "path": relative(root, paths.audio / "Giọng thử.wav"),
                  "timing_path": relative(root, paths.audio / "Mốc giọng.json")},
        "music": {"path": "assets/music/Nhạc thử.mp3.wav", "rights": "original", "ducking": True},
        "caption_placement": {"safe_rect": {"x": 90, "y": 200, "width": 810, "height": 1250}},
        "timeline": rows, "export": {"width": 1080, "height": 1920, "fps": 30, "format": "mp4"},
    })
    write_json(paths.working("audio/Mốc giọng.json"), {"script_revision": 1, "scenes": [
        {"scene_id": "scene_01", "start_s": 0, "end_s": 1.8, "speech_start_s": 0.1, "speech_end_s": 1.5},
        {"scene_id": "scene_02", "start_s": 1.8, "end_s": 3.8, "speech_start_s": 2.05, "speech_end_s": 3.65},
    ]})
    config = root / "test_settings.json"
    write_json(config, {"video": {"width": 180, "height": 320, "target_min_s": 3, "target_max_s": 5}, "subtitles": {"font_size": 17}})
    for name in ("book_analysis.md", "script.md", "storyboard.md", "muse_prompts.md", "publishing.md"):
        paths.working(name).write_text("# Dữ liệu kiểm thử tổng hợp\n", encoding="utf-8")
    return root, paths, config


@pytest.fixture
def synthetic(plan, tools, monkeypatch):
    root, paths, config = plan
    for key, value in tools.executables.items():
        monkeypatch.setenv(f"PENGUIN_{key.upper()}", value)
    for index, (color, fps) in enumerate((("0x1748ae", 24), ("0x318d68", 25)), 1):
        tools.ffmpeg(["-v", "error", "-y", "-f", "lavfi", "-i", f"color={color}:s=180x320:r={fps}:d=2.65",
                      "-vf", "drawbox=x=4:y=6:w=25:h=50:color=yellow:t=fill", "-pix_fmt", "yuv420p",
                      "-c:v", "libx264", paths.clips / f"scene_{index:02d}.mp4"])
    for destination, tone, duration in ((paths.audio / "Giọng thử.wav", 420, 3.8), (root / "assets/music/Nhạc thử.mp3.wav", 155, 1.45)):
        tools.ffmpeg(["-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency={tone}:sample_rate=48000:duration={duration}", destination])
    return root, paths, config
