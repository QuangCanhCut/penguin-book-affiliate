import pytest
from PIL import Image

from penguin_video.assets import inspect_assets
from penguin_video.cli import main, parse_args
from penguin_video.config import load_settings
from penguin_video.io_utils import PipelineError, read_json, sha256, write_json
from penguin_video.media_utils import parse_probe
from penguin_video.models import load_episode
from penguin_video.paths import relative, repository_root, resolve_repo
from penguin_video.pipeline import _promote
from penguin_video.subtitles import validate_subtitle_timing
from penguin_video.timeline import validate_timeline


def options(plan):
    root, paths, config = plan
    return ["--root", str(root), "--config", str(config), "--book", paths.book, "--episode", paths.episode]


def test_paths_and_unicode(plan):
    root, paths, _ = plan
    assert repository_root(paths.clips) == root
    assert resolve_repo(root, r"assets\character\01_biểu cảm.png").is_file()
    assert relative(root, paths.clips).endswith("/clips")
    for name in (r"C:\Windows\a", r"assets\..\README.md", r"\\server\share", "/x", "assets/x:ads"):
        with pytest.raises(PipelineError):
            resolve_repo(root, name)


@pytest.mark.parametrize("override", [
    {"video": {"width": 1079}}, {"preview": {"scale": -0.1}}, {"voice": {"rate": "-99%"}},
    {"audio": {"sample_rate": True}}, {"paths": {"workspace": "../escape"}}, {"bogus": {}},
])
def test_bad_configuration(plan, override):
    root, _, config = plan
    write_json(config, override)
    with pytest.raises(PipelineError):
        load_settings(root, config)


def test_schema_and_edit_order(plan):
    _, paths, _ = plan
    assert [row["scene_id"] for row in load_episode(paths).scenes] == ["scene_01", "scene_02"]
    edit_path = paths.working("edit_plan.json")
    edit = read_json(edit_path)
    edit["timeline"].reverse()
    write_json(edit_path, edit)
    with pytest.raises(PipelineError, match="scene order"):
        load_episode(paths)


def test_invalid_narration_and_missing_script(plan):
    _, paths, _ = plan
    script = paths.working("script.json")
    data = read_json(script)
    data["full_narration"] = "Thay đổi lời thoại."
    write_json(script, data)
    with pytest.raises(PipelineError, match="differs from full_narration"):
        load_episode(paths)
    script.unlink()
    with pytest.raises(PipelineError, match="script.json"):
        load_episode(paths)


def test_media_metadata():
    info = parse_probe({"format": {"duration": "2.5"}, "streams": [
        {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080, "sample_aspect_ratio": "1:1",
         "avg_frame_rate": "30000/1001", "r_frame_rate": "30/1", "side_data_list": [{"rotation": -90}]},
        {"codec_type": "audio", "codec_name": "aac", "sample_rate": "48000", "channels": 2},
    ]})
    assert info["duration_s"] == 2.5
    assert info["video"]["display_height"] == 1920
    assert info["video"]["aspect_ratio"] == pytest.approx(9 / 16)
    assert info["video"]["fps"] == pytest.approx(30000 / 1001)
    assert info["audio"]["sample_rate"] == 48000


def test_asset_inventory(synthetic, tools):
    root, _, config = synthetic
    report = inspect_assets(root, load_settings(root, config), tools, required=False)
    assert report["character"][0]["alpha"]
    assert report["backgrounds"][0]["format"] == "WEBP"
    assert report["music"][0]["rights"] == "unverified"
    assert any(check["status"] == "WARNING" and check["name"] == "sfx" for check in report["checks"])


def test_timeline_continuity():
    rows = [
        {"scene_id": "scene_01", "start_frame": 0, "end_frame": 57, "overlap_frames": 0, "segments": [{"frames": 57}]},
        {"scene_id": "scene_02", "start_frame": 48, "end_frame": 102, "overlap_frames": 9, "segments": [{"frames": 54}]},
    ]
    timeline = {"fps": 30, "total_frames": 102, "duration_s": 3.4, "scenes": rows}
    validate_timeline(timeline)
    rows[1]["overlap_frames"] = 8
    with pytest.raises(PipelineError, match="transition"):
        validate_timeline(timeline)


def test_subtitle_intervals():
    validate_subtitle_timing([{"start_s": 0, "end_s": 1}, {"start_s": 1, "end_s": 1.8}], 2)
    with pytest.raises(PipelineError, match="Invalid subtitle timing"):
        validate_subtitle_timing([{"start_s": 0, "end_s": 1}, {"start_s": 0.9, "end_s": 2.1}], 2)


def test_cli_arguments_and_dry_run(plan):
    _, paths, _ = plan
    assert parse_args(["--stage", "check-assets"]).stage == "check-assets"
    with pytest.raises(SystemExit) as error:
        parse_args(["--stage", "voiceover"])
    assert error.value.code == 2
    checksum = sha256(paths.working("production_state.json"))
    assert main([*options(plan), "--dry-run", "--preview", "--confirm-clips"]) == 0
    assert not paths.working(".pipeline.lock").exists()
    assert sha256(paths.working("production_state.json")) == checksum


def test_script_approval_gate(plan):
    _, paths, _ = plan
    state_file = paths.working("production_state.json")
    state = read_json(state_file)
    state["approved_script_revision"] = None
    write_json(state_file, state)
    assert main([*options(plan), "--stage", "voiceover"]) == 1
    assert not paths.working(".pipeline.lock").exists()
    assert read_json(state_file) == state


def test_operator_block_and_copy_fingerprint(plan):
    _, paths, _ = plan
    state_file = paths.working("production_state.json")
    state = read_json(state_file)
    state.update(status="blocked", blockers=["Insufficient source evidence."])
    write_json(state_file, state)
    with pytest.raises(PipelineError, match="Skill has blocked"):
        load_episode(paths)
    reviewed = paths.working("publishing.md")
    checksum = sha256(reviewed)
    reviewed.write_text("changed after review", encoding="utf-8")
    with pytest.raises(PipelineError, match="Reviewed artifact changed"):
        _promote([(reviewed, paths.final, checksum)], overwrite=False)
    assert not paths.final.exists()


def test_missing_clips(plan, tools, monkeypatch):
    _, paths, _ = plan
    for name, executable in tools.executables.items():
        monkeypatch.setenv(f"PENGUIN_{name.upper()}", executable)
    assert main([*options(plan), "--stage", "probe-clips"]) == 1
    manifest = read_json(paths.working("clip_manifest.json"))
    assert len(manifest["errors"]) == 2
    assert read_json(paths.working("production_state.json"))["status"] == "needs_clips"


def test_synthetic_end_to_end(synthetic, tools):
    _, paths, _ = synthetic
    args = options(synthetic)
    render = [*args, "--stage", "post-production", "--resume"]
    approve = [*args, "--stage", "export", "--approve-final"]
    assert main([*render, "--preview"]) == 1
    assert read_json(paths.working("clip_manifest.json"))["unconfirmed"] == ["scene_01", "scene_02"]
    assert main([*render, "--preview", "--confirm-clips"]) == 0
    preview = paths.renders / "preview.mp4"
    assert tools.probe(preview)["video"]["width"] == 90
    assert main(approve) == 1
    assert main(render) == 0
    draft = paths.renders / "draft.mp4"
    info = tools.probe(draft)
    tools.decode(draft)
    assert (info["video"]["width"], info["video"]["height"], info["video"]["fps"]) == (180, 320, 30)
    assert (info["video"]["codec"], info["audio"]["codec"]) == ("h264", "aac")
    assert info["duration_s"] == pytest.approx(3.8, abs=0.06)
    timeline = read_json(paths.working("timeline.json"))
    assert [scene["scene_id"] for scene in timeline["scenes"]] == ["scene_01", "scene_02"]
    assert timeline["scenes"][1]["overlap_frames"] == 9
    assert timeline["scenes"][1]["cover_overlay"]["x"] == 0.59
    assert timeline["scenes"][1]["caption_placement"] == "bottom"
    assert any("lật trang.mp3.mp3" in warning for warning in timeline["warnings"])
    assert timeline["total_frames"] == 114
    subs = paths.subtitles / "subtitles.srt"
    assert "Mình thử đọc chậm." in " ".join(subs.read_text(encoding="utf-8-sig").split())
    subtitle_frame = paths.working("previews/draft/scene_01_hook.png")
    with Image.open(subtitle_frame) as still:
        cream = sum(1 for red, green, blue in still.convert("RGB").crop((0, 180, 180, 260)).get_flattened_data()
                    if red > 185 and green > 180 and blue > 165 and red >= blue)
    assert cream > 10, "Vietnamese ASS captions should render cream pixels over the synthetic clip"
    report = read_json(paths.working("qc_report.json"))
    assert report["status"] == "REVIEW_REQUIRED" and report["technical_status"] == "PASS"
    assert any(row["status"] == "PASS" and row["name"].startswith("Overlay") for row in report["checks"])
    audio = read_json(paths.audio / "audio_report.json")
    assert audio["ducking_applied"]
    state = read_json(paths.working("production_state.json"))
    assert state["status"] == "awaiting_final_approval"
    original_checkpoint = state["engine"]["stages"]["render"]
    assert main(render) == 0
    assert read_json(paths.working("production_state.json"))["engine"]["stages"]["render"] == original_checkpoint
    assert main([*args, "--stage", "export"]) == 1
    assert main(approve) == 1
    export = [*approve, "--review-id", report["review_id"]]
    assert main(export) == 0
    final_hash = sha256(paths.final)
    assert read_json(paths.working("production_state.json"))["status"] == "complete"
    assert paths.final.with_name("episode_001_publishing.md").is_file()
    edit_file = paths.working("edit_plan.json")
    edit = read_json(edit_file)
    edit["timeline"][1]["highlight_keywords"] = ["nhớ"]
    write_json(edit_file, edit)
    assert main([*args, "--stage", "qc"]) == 1
    assert main(export) == 1
    assert sha256(paths.final) == final_hash
    assert main(render) == 0
    assert read_json(paths.working("production_state.json"))["engine"]["stages"]["render"]["input_hash"] != original_checkpoint["input_hash"]
    assert main(export) == 1  # The new draft requires its own review identifier.
    current_report = read_json(paths.working("qc_report.json"))
    assert main([*approve, "--review-id", current_report["review_id"]]) == 1  # Collision protection.
    assert sha256(paths.final) == final_hash
    assert main([*approve, "--review-id", current_report["review_id"], "--overwrite-approved"]) == 0
    assert sha256(paths.final) == current_report["draft_sha256"] != final_hash


def test_background_aspect_warning(plan, tools):
    root, _, config = plan
    landscape = root / "assets/backgrounds/01_ban_hoc_dem.png"
    Image.new("RGBA", (160, 90), (20, 40, 80, 255)).save(landscape)
    report = inspect_assets(root, load_settings(root, config), tools, required=False)
    bg_checks = [row for row in report["checks"] if row["name"] == "BG01"]
    assert bg_checks and bg_checks[0]["status"] == "WARNING"


def test_edge_tts_synthesis_cache_and_retry(plan, tools, monkeypatch):
    import edge_tts
    from edge_tts.exceptions import EdgeTTSException

    from penguin_video.models import load_episode
    from penguin_video.voiceover import generate_voice

    root, paths, config = plan
    edit_path = paths.working("edit_plan.json")
    edit = read_json(edit_path)
    edit["voice"] = {"provider": "edge", "voice_id": "vi-VN-HoaiMyNeural", "rate": "-5%"}
    write_json(edit_path, edit)

    sample_mp3 = root / "sample.mp3"
    tools.ffmpeg(["-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000:duration=1.8",
                  "-c:a", "libmp3lame", "-q:a", "4", sample_mp3])
    mp3_bytes = sample_mp3.read_bytes()

    async def fake_list_voices():
        return [{"ShortName": "vi-VN-HoaiMyNeural", "Locale": "vi-VN", "Gender": "Female"}]

    calls = []

    class FakeCommunicate:
        def __init__(self, text, voice, **kwargs):
            self.text = text

        async def stream(self):
            calls.append(self.text)
            if len(calls) == 1:
                raise EdgeTTSException("Transient network error")
            words = self.text.strip().split()
            step = 15_000_000 // max(1, len(words))
            yield {"type": "audio", "data": mp3_bytes}
            for idx, word in enumerate(words):
                yield {"type": "WordBoundary", "offset": idx * step, "duration": step - 100_000, "text": word}

    monkeypatch.setattr(edge_tts, "list_voices", fake_list_voices)
    monkeypatch.setattr(edge_tts, "Communicate", FakeCommunicate)

    settings = load_settings(root, config)
    data = load_episode(paths)
    first = generate_voice(paths, data, settings, tools, force=False)
    assert first["provider"] == "edge"
    assert first["voice_id"] == "vi-VN-HoaiMyNeural"
    assert (paths.audio / "voiceover.wav").is_file()
    assert (paths.audio / "voiceover.mp3").is_file()
    assert (paths.audio / "voiceover_timestamps.json").is_file()
    assert len(calls) == 3  # 1 failed attempt + 2 scene successes
    assert all(scene["boundaries"] and scene["boundaries"][0]["type"] == "WordBoundary" for scene in first["scenes"])

    calls.clear()
    second = generate_voice(paths, data, settings, tools, force=False)
    assert calls == []
    assert second["duration_s"] == pytest.approx(first["duration_s"], abs=1e-6)


def test_timeline_short_clip_slowdown_hold_broll_and_deficit(synthetic, tools):
    from penguin_video.clips import inspect_clips
    from penguin_video.models import load_episode
    from penguin_video.timeline import build_timeline

    root, paths, config = synthetic
    settings = load_settings(root, config)
    data = load_episode(paths)
    manifest = inspect_clips(paths, data, tools, confirm=True)
    timings = {
        "duration_s": 4.2,
        "scenes": [
            {"scene_id": "scene_01", "start_s": 0.0, "end_s": 2.95, "speech_start_s": 0.1, "speech_end_s": 2.8},
            {"scene_id": "scene_02", "start_s": 2.95, "end_s": 4.2, "speech_start_s": 3.05, "speech_end_s": 4.1},
        ],
    }
    timeline = build_timeline(paths, data, manifest, timings, settings, tools)
    seg = timeline["scenes"][0]["segments"][0]
    assert settings["timeline"]["min_speed"] <= seg["speed"] < 1.0

    # Too short without B-roll raises PipelineError naming missing seconds.
    long_timings = {
        "duration_s": 5.5,
        "scenes": [
            {"scene_id": "scene_01", "start_s": 0.0, "end_s": 4.5, "speech_start_s": 0.1, "speech_end_s": 4.4},
            {"scene_id": "scene_02", "start_s": 4.5, "end_s": 5.5, "speech_start_s": 4.6, "speech_end_s": 5.4},
        ],
    }
    with pytest.raises(PipelineError, match="more on-screen Muse footage is needed"):
        build_timeline(paths, data, manifest, long_timings, settings, tools)

    # Supplying approved B-roll resolves the deficit with two segments.
    broll_path = paths.clips / "broll_01.mp4"
    tools.ffmpeg(["-v", "error", "-y", "-f", "lavfi", "-i", "color=0x884422:s=180x320:r=30:d=3.0",
                  "-pix_fmt", "yuv420p", "-c:v", "libx264", broll_path])
    edit_path = paths.working("edit_plan.json")
    edit = read_json(edit_path)
    edit["timeline"][0]["broll"] = {"path": relative(root, broll_path), "rights": "approved"}
    write_json(edit_path, edit)
    data = load_episode(paths)
    with_broll = build_timeline(paths, data, manifest, long_timings, settings, tools)
    assert len(with_broll["scenes"][0]["segments"]) == 2


def test_subtitle_ass_highlight_and_placement(plan):
    import unicodedata

    from penguin_video.models import load_episode
    from penguin_video.subtitles import generate_subtitles

    root, paths, config = plan
    settings = load_settings(root, config)
    data = load_episode(paths)
    timeline = {
        "duration_s": 3.8,
        "caption_safe_area": None,
        "scenes": [
            {"scene_id": "scene_01", "caption_placement": "top", "highlight_keywords": ["chậm"]},
            {"scene_id": "scene_02", "caption_placement": {"position": "middle", "x": 0.45, "y": 0.5},
             "highlight_keywords": [unicodedata.normalize("NFD", "nhớ")]},
        ],
    }
    timings = {
        "duration_s": 3.8,
        "scenes": [
            {"scene_id": "scene_01", "text": data.scenes[0]["narration"], "start_s": 0.0, "end_s": 1.8,
             "speech_start_s": 0.1, "speech_end_s": 1.5, "boundaries": []},
            {"scene_id": "scene_02", "text": data.scenes[1]["narration"], "start_s": 1.8, "end_s": 3.8,
             "speech_start_s": 2.0, "speech_end_s": 3.6, "boundaries": []},
        ],
    }
    report = generate_subtitles(paths, data, timeline, timings, settings)
    assert report["cue_count"] == 2
    ass_text = (paths.subtitles / "subtitles.ass").read_text(encoding="utf-8-sig")
    srt_text = (paths.subtitles / "subtitles.srt").read_text(encoding="utf-8-sig")
    assert "&H00E6EFF5" in ass_text
    assert ass_text.count("&H007EC1EB") == 2
    assert r"\an8\pos(" in ass_text
    assert r"\an5\pos(" in ass_text
    normalized_srt = " ".join(srt_text.split())
    assert "Mình thử đọc chậm." in normalized_srt
    assert "Cậu nhớ điều gì?" in normalized_srt


def test_fast_mode_export_gate(synthetic):
    _, paths, _ = synthetic
    state_file = paths.working("production_state.json")
    state = read_json(state_file)
    state["mode"] = "fast"
    write_json(state_file, state)

    args = options(synthetic)
    assert main([*args, "--stage", "post-production", "--confirm-clips", "--resume"]) == 0
    review_id = read_json(paths.working("qc_report.json"))["review_id"]
    assert main([*args, "--stage", "export"]) == 1
    assert main([*args, "--stage", "export", "--reviewed"]) == 1
    assert main([*args, "--stage", "export", "--reviewed", "--review-id", review_id]) == 0
    assert paths.final.is_file()
