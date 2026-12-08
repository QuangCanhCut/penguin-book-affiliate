"""Tests for single-word dynamic captions and loop/trim video production."""

import wave
from pathlib import Path

import pytest
from PIL import Image

from penguin_video.io_utils import PipelineError, read_json
from penguin_video.loop_production import produce_loop_video
from penguin_video.single_word_captions import (
    build_single_word_ass,
    choose_font_size,
    normalize_word_timestamps,
    verify_single_word_exclusivity,
)

REPO = Path(__file__).resolve().parent.parent
FONT_PATH = REPO / "assets/fonts/BeVietnamPro-SemiBold.ttf"


def test_normalize_word_timestamps_resolves_overlaps_and_splits_merged_tokens():
    raw = [
        {"word": "Đừng,", "start_s": 0.10, "end_s": 0.45, "probability": 0.95},
        {"word": "bao giờ", "start_s": 0.40, "end_s": 1.00, "probability": 0.90},
        {"word": "từ", "start_s": 1.40, "end_s": 1.65, "probability": 0.92},
        {"word": "bỏ.", "start_s": 1.62, "end_s": 2.10, "probability": 0.98},
    ]
    norm = normalize_word_timestamps(raw, 2.5)
    assert [w["word"] for w in norm] == ["Đừng", "bao", "giờ", "từ", "bỏ"]
    for prev, curr in zip(norm, norm[1:]):
        assert prev["end_cs"] <= curr["start_cs"]
        assert prev["end_s"] <= curr["start_s"]
    # Silence gap [1.00, 1.40] must remain empty
    assert norm[2]["end_s"] == pytest.approx(1.0, abs=0.01)
    assert norm[3]["start_s"] == pytest.approx(1.4, abs=0.01)


def test_build_single_word_ass_and_exclusivity(tmp_path):
    if not FONT_PATH.is_file():
        pytest.skip("BeVietnamPro-SemiBold.ttf not present")
    words = normalize_word_timestamps([
        {"word": "Trọn", "start_s": 0.2, "end_s": 0.55},
        {"word": "vẹn", "start_s": 0.55, "end_s": 0.95},
        {"word": "nhưng", "start_s": 1.4, "end_s": 1.49},  # fast word (90 ms)
    ], 2.0)
    ass_text = build_single_word_ass(words, font_path=FONT_PATH, y_ratio=0.445)
    ass_path = tmp_path / "captions.ass"
    ass_path.write_text(ass_text, encoding="utf-8")

    result = verify_single_word_exclusivity(ass_path, 2.0)
    assert result == {"event_count": 3, "all_single_word": True, "zero_overlaps": True}
    assert r"\pos(540,854)" in ass_text
    assert r"\fscx94\fscy94" in ass_text
    assert r"\t(0,40,0.5,\fscx100\fscy100)" in ass_text  # adapted animation for 90 ms fast word (round(90*0.45)=40)
    assert "BorderStyle" in ass_text

    # Dynamic font sizing stays inside [80, 100]
    short_fs = choose_font_size("Đó", FONT_PATH, 770)
    long_fs = choose_font_size("khoảnhkhắc", FONT_PATH, 770)
    assert 80 <= long_fs <= short_fs <= 100

    # Multi-word cue in ASS must be rejected by exclusivity validator
    bad_ass = tmp_path / "bad.ass"
    bad_ass.write_text(ass_text.replace("Trọn", "Trọn vẹn"), encoding="utf-8")
    with pytest.raises(PipelineError, match="strictly 1 word"):
        verify_single_word_exclusivity(bad_ass, 2.0)


def test_produce_loop_video_looping_and_trimming(tmp_path, tools, monkeypatch):
    if not FONT_PATH.is_file():
        pytest.skip("BeVietnamPro-SemiBold.ttf not present")
    root = tmp_path / "repo"
    for d in ("assets/fonts", "config", "input", "output", "work"):
        (root / d).mkdir(parents=True, exist_ok=True)
    for key, val in tools.executables.items():
        monkeypatch.setenv(f"PENGUIN_{key.upper()}", val)
    (root / "config/video_settings.json").write_text(
        (REPO / "config/video_settings.json").read_text(encoding="utf-8"), encoding="utf-8"
    )
    (root / "assets/fonts/BeVietnamPro-SemiBold.ttf").write_bytes(FONT_PATH.read_bytes())

    # Create 2.4s audio + 1.5s video (audio > video -> must loop seamlessly & mute MP4 audio)
    audio_path = root / "input/audio.wav"
    video_path = root / "input/loop.mp4"
    tools.ffmpeg(["-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=320:sample_rate=44100:duration=2.4",
                  "-ac", "2", str(audio_path)])
    tools.ffmpeg(["-v", "error", "-y", "-f", "lavfi", "-i", "color=0x336699:s=180x320:r=24:d=1.5",
                  "-f", "lavfi", "-i", "sine=frequency=1500:sample_rate=48000:duration=1.5",
                  "-pix_fmt", "yuv420p", "-c:v", "libx264", "-c:a", "aac", str(video_path)])

    wt_path = root / "wt.json"
    import json
    wt_path.write_text(json.dumps({
        "language": "vi",
        "transcript": "Bình yên thôi",
        "words": [
            {"word": "Bình", "start_s": 0.2, "end_s": 0.7},
            {"word": "yên", "start_s": 0.75, "end_s": 1.3},
            {"word": "thôi", "start_s": 1.5, "end_s": 2.1},
        ],
    }, ensure_ascii=False), encoding="utf-8")

    res = produce_loop_video(
        root,
        root / "input",
        root / "output",
        work_dir=root / "work",
        word_timestamps_path=wt_path,
    )
    final_mp4 = res["final_video"]
    probe = tools.probe(final_mp4)
    tools.decode(final_mp4)
    assert (probe["video"]["width"], probe["video"]["height"], probe["video"]["fps"]) == (1080, 1920, 30)
    assert probe["duration_s"] == pytest.approx(2.4, abs=0.06)
    timeline = read_json(root / "output/edit_timeline.json")
    assert timeline["source_video"]["action"] == "loop"
    assert timeline["source_video"]["loop_count"] == 2
    assert timeline["source_video"]["audio_muted"] is True
    assert all((root / "output" / f).is_file() for f in (
        "transcript.txt", "word_timestamps.json", "captions.ass", "edit_timeline.json", "final_video.mp4", "quality_report.md"
    ))
