"""Independent tests for MODE B (Audio-first) analysis, validation, post-production, and export."""

import importlib.util
import math
import struct
import sys
import types
import wave
from pathlib import Path

import pytest
from PIL import Image

from penguin_video.audio_analysis import analyze_audio
from penguin_video.cli import main
from penguin_video.config import load_settings
from penguin_video.io_utils import PipelineError, read_json, sha256, write_json
from penguin_video.models import load_episode
from penguin_video.paths import EpisodePaths, relative

SKILL_VALIDATOR = Path(__file__).resolve().parent.parent / ".agent/skills/penguin-book-video/scripts/validate_episode.py"


def _load_validator():
    spec = importlib.util.spec_from_file_location("penguin_skill_validator_test", SKILL_VALIDATOR)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_modulated_wav(path: Path, sample_rate: int = 48000) -> float:
    """Create a 6.0s stereo WAV with quiet intro, buildup, loud climax, silence gap, and outro."""
    segments = [
        (1.4, 220.0, 0.08),   # 0.0 - 1.4s: quiet intro
        (1.6, 330.0, 0.25),   # 1.4 - 3.0s: buildup
        (1.2, 440.0, 0.65),   # 3.0 - 4.2s: climax
        (0.6, 0.0, 0.0),      # 4.2 - 4.8s: silence gap (>= 0.35s)
        (1.2, 260.0, 0.16),   # 4.8 - 6.0s: outro
    ]
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for dur, freq, amp in segments:
            count = round(dur * sample_rate)
            for i in range(count):
                val = round(amp * 32767 * math.sin(2 * math.pi * freq * i / sample_rate)) if freq > 0 else 0
                frames.extend(struct.pack("<hh", val, val))
        wf.writeframes(frames)
    return sum(d for d, _, _ in segments)


@pytest.fixture
def audio_first_env(tmp_path, tools, monkeypatch):
    root = tmp_path / "Dự án Audio"
    for folder in (
        root / "assets/character",
        root / "assets/backgrounds",
        root / "assets/music",
        root / "assets/sfx",
        root / "input_audio",
        root / "workspace",
        root / "output_videos",
    ):
        folder.mkdir(parents=True, exist_ok=True)
    for key, value in tools.executables.items():
        monkeypatch.setenv(f"PENGUIN_{key.upper()}", value)

    bg1 = root / "assets/backgrounds/01_ban_hoc_dem.png"
    bg2 = root / "assets/backgrounds/05_ban_hoc_nang_sang.png"
    ch1 = root / "assets/character/03_anxious_overthinking.png"
    ch2 = root / "assets/character/06_hopeful_relieved.png"
    Image.new("RGB", (90, 160), "#243b6b").save(bg1)
    Image.new("RGB", (90, 160), "#d9b98b").save(bg2)
    Image.new("RGBA", (90, 160), (20, 40, 80, 200)).save(ch1)
    Image.new("RGBA", (90, 160), (200, 180, 140, 200)).save(ch2)

    source_wav = root / "input_audio/healing_sound.wav"
    duration_s = _write_modulated_wav(source_wav)
    config = root / "audio_first_settings.json"
    write_json(config, {
        "video": {"width": 180, "height": 320},
        "subtitles": {"font_size": 17},
        "audio_first": {"min_duration_s": 3, "max_duration_s": 120},
    })
    return root, config, source_wav, duration_s


def _build_scene_plan(root: Path, paths: EpisodePaths, source_wav: Path, duration_s: float) -> dict:
    return {
        "schema_version": 1,
        "production_mode": "audio_first",
        "plan_revision": 1,
        "project_slug": paths.book,
        "episode_id": paths.episode,
        "title": "Bình yên sau áp lực",
        "theme": "healing",
        "source_audio": {
            "path": relative(root, source_wav),
            "sha256": sha256(source_wav),
            "duration_s": duration_s,
            "sample_rate": 48000,
            "channels": 2,
            "rights_status": "original",
            "rights_note": "Synthetic test fixture owned by test suite",
        },
        "timing_status": "measured",
        "muse_clip_duration_s": 5.0,
        "reference_mode": "multiple",
        "audio_generation_policy": "mute_muse_keep_master_audio",
        "book_promotion_enabled": False,
        "scenes": [
            {
                "scene_id": "scene_01",
                "start_s": 0.0,
                "end_s": 2.4,
                "required_duration_s": 2.4,
                "phase": "hook",
                "audio_segment": {
                    "transcript_text": "Có những ngày mệt mỏi.",
                    "is_speech": True,
                    "audio_energy": "low",
                    "music_cue": "Soft intro",
                    "key_line": True,
                },
                "emotional_objective": "Hook đồng cảm",
                "visual_concept": "Chim cánh cụt ngồi bên bàn học đêm mưa",
                "character_id": "CH03",
                "character_path": "assets/character/03_anxious_overthinking.png",
                "character_expression": "lo âu, suy tư",
                "character_action": "Nhìn xuống tách trà ấm, thở chậm",
                "reference_assets": [
                    "assets/backgrounds/01_ban_hoc_dem.png",
                    "assets/character/03_anxious_overthinking.png",
                ],
                "background_id": "BG01",
                "background_path": "assets/backgrounds/01_ban_hoc_dem.png",
                "environment": "Bàn học đêm có ánh đèn vàng ấm và cửa sổ mưa",
                "lighting_and_palette": "Warm amber lamp vs cool rainy blue",
                "shot": "medium",
                "camera_angle": "Eye-level slightly left",
                "camera_movement": "Slow subtle push-in",
                "start_frame_requirement": "Penguin seated looking down",
                "end_frame_requirement": "Soft exhale, gaze toward window",
                "image_prompt_en": "Vertical 9:16 cozy lo-fi 2D anime penguin in cream sweater and round glasses at rainy desk.",
                "video_prompt_en": "Slow breathing and gentle blink, raindrops slide down window, silent output.",
                "negative_constraints_en": "extra limbs, deformed glasses, text, captions, dialogue, music",
                "transition_in": "cut",
                "transition_out": "fadeblack",
                "overlap_s": 0.0,
                "muse_instructions_vi": "Tải BG01 và CH03, tạo clip 9:16 im lặng.",
                "sfx_optional": [],
                "mute_generated_audio": True,
                "clip_path": f"workspace/{paths.book}/{paths.episode}/clips/scene_01.mp4",
            },
            {
                "scene_id": "scene_02",
                "start_s": 2.4,
                "end_s": duration_s,
                "required_duration_s": round(duration_s - 2.4, 3),
                "phase": "release",
                "audio_segment": {
                    "transcript_text": "Rồi nắng sáng sẽ về.",
                    "is_speech": True,
                    "audio_energy": "climax",
                    "music_cue": "Warm lift then resolve",
                    "key_line": True,
                },
                "emotional_objective": "Giải tỏa và hy vọng",
                "visual_concept": "Ánh nắng sáng chiếu qua bàn học, chim cánh cụt mỉm cười nhẹ",
                "character_id": "CH06",
                "character_path": "assets/character/06_hopeful_relieved.png",
                "character_expression": "nhẹ nhõm, hy vọng",
                "character_action": "Ngẩng đầu đón nắng sớm",
                "reference_assets": [
                    "assets/backgrounds/05_ban_hoc_nang_sang.png",
                    "assets/character/06_hopeful_relieved.png",
                ],
                "background_id": "BG05",
                "background_path": "assets/backgrounds/05_ban_hoc_nang_sang.png",
                "environment": "Bàn học tràn nắng buổi sáng với cây xanh",
                "lighting_and_palette": "Soft golden morning daylight",
                "shot": "close",
                "camera_angle": "Front 3/4 eye-level",
                "camera_movement": "Locked shot with warm light shimmer",
                "start_frame_requirement": "Penguin lifting chin into morning light",
                "end_frame_requirement": "Calm relieved expression",
                "image_prompt_en": "Vertical 9:16 cozy lo-fi 2D anime penguin relieved in sunlit study room.",
                "video_prompt_en": "Gentle head lift and soft blink in warm morning breeze, silent output.",
                "negative_constraints_en": "extra limbs, deformed glasses, text, captions, dialogue, music",
                "transition_in": "fadeblack",
                "transition_out": "cut",
                "overlap_s": 0.25,
                "muse_instructions_vi": "Tải BG05 và CH06, tạo clip 9:16 im lặng.",
                "sfx_optional": [],
                "mute_generated_audio": True,
                "clip_path": f"workspace/{paths.book}/{paths.episode}/clips/scene_02.mp4",
            },
        ],
    }


def test_analyze_audio_measured_vs_inferred_and_no_fabrication(audio_first_env):
    root, config, source_wav, duration_s = audio_first_env
    exit_code = main([
        "--root", str(root), "--config", str(config),
        "--project", "kenh-chua-lanh", "--episode", "episode_001",
        "--stage", "analyze-audio", "--audio", str(source_wav),
        "--asr-backend", "none", "--muse-max-s", "4.0",
    ])
    assert exit_code == 0
    ep = EpisodePaths(root, "kenh-chua-lanh", "episode_001")
    analysis = read_json(ep.working("audio_analysis.json"))
    arc = read_json(ep.working("emotional_arc.json"))
    state = read_json(ep.working("production_state.json"))

    assert analysis["production_mode"] == "audio_first"
    assert analysis["measured"]["duration_s"] == pytest.approx(duration_s, abs=0.05)
    assert len(analysis["measured"]["silences"]) >= 1
    assert analysis["measured"]["energy_summary"]["climax_windows"]
    assert analysis["measured"]["transcript"]["status"] == "unavailable"
    assert analysis["measured"]["transcript"]["segments"] == []
    assert not ep.working("transcript.srt").exists(), "Must never fabricate transcript.srt when ASR is unavailable"
    assert analysis["inferred"]["suggested_scene_windows"][0]["start_s"] == 0.0
    assert analysis["inferred"]["suggested_scene_windows"][-1]["end_s"] == pytest.approx(duration_s, abs=0.05)
    assert all(w["duration_s"] <= 4.05 for w in analysis["inferred"]["suggested_scene_windows"])
    assert arc["segments"]
    assert state["production_mode"] == "audio_first"
    assert state["status"] == "awaiting_audio_analysis"


def test_analyze_audio_with_supplied_srt_and_mock_faster_whisper(audio_first_env, monkeypatch):
    root, config, source_wav, duration_s = audio_first_env
    srt_input = root / "input_audio/provided.srt"
    srt_input.write_text(
        "1\n00:00:00,200 --> 00:00:02,200\nCó những ngày mệt mỏi.\n\n"
        "2\n00:00:02,600 --> 00:00:05,500\nRồi nắng sáng sẽ về.\n",
        encoding="utf-8",
    )
    settings = load_settings(root, config)
    from penguin_video.media_utils import Media

    ep1 = EpisodePaths(root, "du-an-srt", "episode_001")
    res_srt = analyze_audio(ep1, source_wav, settings, Media(settings, root), transcript_path=srt_input)
    assert res_srt["measured"]["transcript"]["status"] == "supplied_srt"
    assert len(res_srt["measured"]["transcript"]["segments"]) == 2
    assert ep1.working("transcript.srt").is_file()
    assert read_json(ep1.working("production_state.json"))["status"] == "awaiting_storyboard_approval"

    # Mock local faster_whisper module dynamically
    class FakeWord:
        def __init__(self, word, start, end):
            self.word, self.start, self.end = word, start, end

    class FakeSeg:
        def __init__(self, start, end, text, words):
            self.start, self.end, self.text, self.words = start, end, text, words

    class FakeWhisperModel:
        def __init__(self, *args, **kwargs):
            pass

        def transcribe(self, *args, **kwargs):
            segs = [
                FakeSeg(0.15, 2.1, "Có những ngày mệt mỏi.", [FakeWord("Có", 0.15, 0.5), FakeWord("những", 0.5, 0.9), FakeWord("ngày", 0.9, 1.3), FakeWord("mệt", 1.3, 1.7), FakeWord("mỏi.", 1.7, 2.1)]),
                FakeSeg(2.6, 5.4, "Rồi nắng sáng sẽ về.", [FakeWord("Rồi", 2.6, 3.1), FakeWord("nắng", 3.1, 3.6), FakeWord("sáng", 3.6, 4.2), FakeWord("sẽ", 4.2, 4.8), FakeWord("về.", 4.8, 5.4)]),
            ]
            info = types.SimpleNamespace(language="vi", language_probability=0.98)
            return segs, info

    fake_mod = types.ModuleType("faster_whisper")
    fake_mod.WhisperModel = FakeWhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", fake_mod)
    orig_find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *a, **kw: object() if name == "faster_whisper" else orig_find_spec(name, *a, **kw),
    )

    ep2 = EpisodePaths(root, "du-an-whisper", "episode_001")
    res_fw = analyze_audio(ep2, source_wav, settings, Media(settings, root), language="vi")
    assert res_fw["measured"]["transcript"]["status"] == "transcribed"
    assert res_fw["measured"]["transcript"]["timing_granularity"] == "word"
    assert len(res_fw["measured"]["transcript"]["words"]) == 10
    assert ep2.working("transcript.srt").is_file()


def test_validate_scene_plan_schema_and_contiguity(audio_first_env):
    root, _, source_wav, duration_s = audio_first_env
    paths = EpisodePaths(root, "du-an-validate", "episode_001")
    paths.directory.mkdir(parents=True, exist_ok=True)
    plan = _build_scene_plan(root, paths, source_wav, duration_s)
    write_json(paths.working("scene_plan.json"), plan)

    validator = _load_validator()
    assert validator.validate(root, paths.directory, clips=False, mode="auto") == []

    # Break contiguity -> validator must reject
    broken = read_json(paths.working("scene_plan.json"))
    broken["scenes"][1]["start_s"] = 3.0
    write_json(paths.working("scene_plan.json"), broken)
    errors = validator.validate(root, paths.directory, clips=False, mode="audio_first")
    assert any("contiguous" in e for e in errors)


def test_mode_b_rejects_voiceover_stage(audio_first_env):
    root, config, source_wav, duration_s = audio_first_env
    paths = EpisodePaths(root, "du-an-no-tts", "episode_001")
    paths.clips.mkdir(parents=True, exist_ok=True)
    write_json(paths.working("scene_plan.json"), _build_scene_plan(root, paths, source_wav, duration_s))
    write_json(paths.working("production_state.json"), {
        "schema_version": 1, "production_mode": "audio_first",
        "book_slug": paths.book, "episode_id": paths.episode, "mode": "quality",
        "status": "awaiting_muse_clips", "script_revision": 1,
        "approved_script_revision": 1, "approved_prompt_revision": 1,
        "expected_clips": ["scene_01", "scene_02"], "received_clips": [],
        "blockers": [], "final_path": None, "updated_at": "2026-12-08T00:00:00Z",
    })
    assert main(["--root", str(root), "--config", str(config), "--project", paths.book, "--episode", paths.episode, "--stage", "voiceover"]) == 1


def test_mode_b_synthetic_end_to_end(audio_first_env, tools):
    root, config, source_wav, duration_s = audio_first_env
    srt_input = root / "input_audio/subs.srt"
    srt_input.write_text(
        "1\n00:00:00,200 --> 00:00:02,800\nCó những ngày mệt mỏi lắm.\n\n"
        "2\n00:00:03,100 --> 00:00:05,700\nRồi nắng sáng sẽ về thôi.\n",
        encoding="utf-8",
    )
    proj, ep_id = "chua-lanh", "episode_001"
    base_args = ["--root", str(root), "--config", str(config), "--project", proj, "--episode", ep_id]

    assert main([*base_args, "--stage", "analyze-audio", "--audio", str(source_wav), "--transcript-path", str(srt_input)]) == 0
    paths = EpisodePaths(root, proj, ep_id)

    # Complete Stage 2-4 creative artifacts & approval checkpoint
    write_json(paths.working("scene_plan.json"), _build_scene_plan(root, paths, source_wav, duration_s))
    for md_name in ("storyboard.md", "muse_prompts.md"):
        paths.working(md_name).write_text("# Synthetic MODE B fixture\n", encoding="utf-8")
    state = read_json(paths.working("production_state.json"))
    state.update(
        status="awaiting_muse_clips",
        approved_script_revision=1,
        approved_prompt_revision=1,
        expected_clips=["scene_01", "scene_02"],
    )
    write_json(paths.working("production_state.json"), state)

    # Create synthetic Muse clips WITH loud unwanted audio tone to confirm Stage 5 mutes Muse audio!
    for idx, (color, dur) in enumerate((("0x223366", 3.0), ("0xaa8855", 4.2)), 1):
        tools.ffmpeg([
            "-v", "error", "-y",
            "-f", "lavfi", "-i", f"color={color}:s=180x320:r=24:d={dur}",
            "-f", "lavfi", "-i", f"sine=frequency=1100:sample_rate=48000:duration={dur}",
            "-vf", "drawbox=x=10:y=10:w=30:h=40:color=white:t=fill",
            "-pix_fmt", "yuv420p", "-c:v", "libx264", "-c:a", "aac",
            paths.clips / f"scene_{idx:02d}.mp4",
        ])

    # Dry-run shows audio_first stage sequence
    assert main([*base_args, "--stage", "post-production", "--dry-run"]) == 0

    # Preview then full draft
    assert main([*base_args, "--stage", "post-production", "--preview", "--confirm-clips", "--resume"]) == 0
    assert (paths.renders / "preview.mp4").is_file()
    assert main([*base_args, "--stage", "post-production", "--resume"]) == 0

    draft = paths.renders / "draft.mp4"
    info = tools.probe(draft)
    tools.decode(draft)
    assert (info["video"]["width"], info["video"]["height"], info["video"]["fps"]) == (180, 320, 30)
    assert (info["video"]["codec"], info["audio"]["codec"]) == ("h264", "aac")
    assert info["duration_s"] == pytest.approx(duration_s, abs=0.06)

    timeline = read_json(paths.working("edit_timeline.json"))
    assert timeline["production_mode"] == "audio_first"
    assert timeline["music"] is None
    assert timeline["audio_events"] == []
    assert timeline["scenes"][1]["transition_in"] == "fadeblack"

    audio_rep = read_json(paths.audio / "audio_report.json")
    assert audio_rep["production_mode"] == "audio_first"
    assert audio_rep["master_audio_preserved"] is True
    assert audio_rep["muse_audio_muted"] is True
    assert audio_rep["ducking_applied"] is False

    assert paths.working("quality_report.md").is_file()
    qc = read_json(paths.working("qc_report.json"))
    assert qc["technical_status"] == "PASS"

    # Cache reuse check
    before_render = read_json(paths.working("production_state.json"))["engine"]["stages"]["render"]
    assert main([*base_args, "--stage", "post-production", "--resume"]) == 0
    assert read_json(paths.working("production_state.json"))["engine"]["stages"]["render"] == before_render

    # Export gate & final_video.mp4
    assert main([*base_args, "--stage", "export", "--approve-final"]) == 1
    assert main([*base_args, "--stage", "export", "--approve-final", "--review-id", qc["review_id"]]) == 0
    assert paths.final_audio_first.is_file()
    assert paths.final_audio_first.with_name("quality_report.md").is_file()


def test_mode_b_instrumental_no_speech_renders_cleanly(audio_first_env, tools):
    root, config, source_wav, duration_s = audio_first_env
    proj, ep_id = "nhac-khong-loi", "episode_001"
    base_args = ["--root", str(root), "--config", str(config), "--project", proj, "--episode", ep_id]
    assert main([*base_args, "--stage", "analyze-audio", "--audio", str(source_wav), "--asr-backend", "none"]) == 0

    paths = EpisodePaths(root, proj, ep_id)
    plan = _build_scene_plan(root, paths, source_wav, duration_s)
    for scene in plan["scenes"]:
        scene["audio_segment"]["transcript_text"] = ""
        scene["audio_segment"]["is_speech"] = False
    write_json(paths.working("scene_plan.json"), plan)
    for md_name in ("storyboard.md", "muse_prompts.md"):
        paths.working(md_name).write_text("# Instrumental fixture\n", encoding="utf-8")
    state = read_json(paths.working("production_state.json"))
    state.update(
        status="awaiting_muse_clips",
        approved_script_revision=1,
        approved_prompt_revision=1,
        expected_clips=["scene_01", "scene_02"],
    )
    write_json(paths.working("production_state.json"), state)

    for idx, dur in enumerate((3.0, 4.2), 1):
        tools.ffmpeg([
            "-v", "error", "-y", "-f", "lavfi", "-i", f"color=0x334455:s=180x320:r=24:d={dur}",
            "-pix_fmt", "yuv420p", "-c:v", "libx264", paths.clips / f"scene_{idx:02d}.mp4",
        ])

    assert main([*base_args, "--stage", "post-production", "--confirm-clips", "--resume"]) == 0
    sub_rep = read_json(paths.subtitles / "subtitle_report.json")
    assert sub_rep["cue_count"] == 0
    assert read_json(paths.working("qc_report.json"))["technical_status"] == "PASS"
