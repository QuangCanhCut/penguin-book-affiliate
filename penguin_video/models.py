"""Load the canonical Skill contract and validate editing extensions."""

import importlib.util
import math
from dataclasses import dataclass
from pathlib import Path

from .io_utils import PipelineError, digest, read_json
from .paths import EpisodePaths, resolve_repo

STATUSES = {
    "awaiting_source", "awaiting_topic", "awaiting_script_approval", "awaiting_prompt_approval",
    "awaiting_audio", "awaiting_audio_analysis", "awaiting_storyboard_approval",
    "awaiting_muse_clips", "needs_clips", "editing", "awaiting_final_approval", "complete", "blocked",
}
PRODUCTION_MODES = {"script_first", "audio_first"}
READY_STATES = {"awaiting_muse_clips", "needs_clips", "editing", "awaiting_final_approval", "complete", "blocked"}
SKILL = Path(__file__).resolve().parent.parent / ".agent/skills/penguin-book-video"


@dataclass(frozen=True)
class EpisodeData:
    script: dict
    edit: dict
    state: dict
    production_mode: str = "script_first"

    @property
    def scenes(self) -> list[dict]:
        return self.script["scenes"]


def _object(path: Path) -> dict:
    data = read_json(path)
    if not isinstance(data, dict):
        raise PipelineError(f"Expected a JSON object in {path}")
    return data


def load_state(paths: EpisodePaths) -> dict:
    state = _object(paths.working("production_state.json"))
    mode_kind = state.get("production_mode", "script_first")
    checks = [
        type(state.get("schema_version")) is int and state["schema_version"] == 1,
        mode_kind in PRODUCTION_MODES,
        state.get("book_slug") == paths.book and state.get("episode_id") == paths.episode,
        state.get("mode") in ("quality", "fast") and state.get("status") in sorted(STATUSES),
        type(state.get("script_revision")) is int and state["script_revision"] > 0,
        all(state.get(key) is None or (type(state[key]) is int and state[key] > 0)
            for key in ("approved_script_revision", "approved_prompt_revision")),
        all(isinstance(state.get(key), list) and all(isinstance(item, str) for item in state[key])
            for key in ("expected_clips", "received_clips", "blockers")),
        isinstance(state.get("engine", {}), dict),
    ]
    if not all(checks):
        raise PipelineError("production_state.json has invalid identity, status, mode, revision or lists")
    return state


def _validate_script(paths: EpisodePaths, *, mode: str = "script_first") -> None:
    validator_path = SKILL / "scripts/validate_episode.py"
    spec = importlib.util.spec_from_file_location("penguin_skill_validator", validator_path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
        errors = module.validate(paths.root, paths.directory, workspace=paths.workspace, mode=mode)
    except (ImportError, OSError, ValueError) as exc:
        raise PipelineError(f"Cannot validate episode contract: {exc}. Install requirements.txt and check the Skill files.") from exc
    if errors:
        label = "Scene plan contract failed:\n" if mode == "audio_first" else "Script contract failed:\n"
        raise PipelineError(label + "\n".join(errors))


def finite(value, name: str, minimum: float = 0, maximum: float = math.inf) -> float:
    if type(value) not in (int, float) or not math.isfinite(value) or not minimum <= value <= maximum:
        raise PipelineError(f"{name} must be numeric in [{minimum}, {maximum}]")
    return float(value)


def _default_audio_first_edit(plan: dict) -> dict:
    return {
        "schema_version": 1,
        "script_revision": plan["plan_revision"],
        "timing_status": plan["timing_status"],
        "voice": {"provider": "external", "path": plan["source_audio"]["path"], "timing_path": None},
        "music": {"path": None, "rights": "original", "ducking": False},
        "caption_placement": {"safe_rect": {"x": 90, "y": 200, "width": 810, "height": 1250}},
        "timeline": [
            {
                "scene_id": scene["scene_id"],
                "clip_path": scene["clip_path"],
                "source_in_s": 0.0,
                "source_out_s": None,
                "transition_in": scene["transition_in"],
                "overlap_s": scene["overlap_s"],
                "speed": 1.0,
                "gentle_zoom": False,
                "source_audio": {"clean_ambience": not scene["mute_generated_audio"]},
                "sfx": None,
                "caption_placement": "bottom_safe_center",
                "highlight_keywords": [],
                "cover_overlay": False,
            }
            for scene in plan["scenes"]
        ],
        "export": {"width": 1080, "height": 1920, "fps": 30, "format": "mp4"},
    }


def _normalize_audio_first_plan(plan: dict) -> dict:
    return {
        **plan,
        "script_revision": plan["plan_revision"],
        "scenes": [
            {
                **scene,
                "beat": scene["phase"],
                "target_duration_s": scene["required_duration_s"],
                "narration": scene["audio_segment"]["transcript_text"],
                "cover_path": None,
            }
            for scene in plan["scenes"]
        ],
    }


def load_episode(paths: EpisodePaths, *, voice_only: bool = False) -> EpisodeData:
    state = load_state(paths)
    production_mode = state.get("production_mode", "script_first")
    revision = state["script_revision"]
    if production_mode == "audio_first":
        if state["status"] not in READY_STATES or state.get("approved_prompt_revision") != revision:
            raise PipelineError(
                f"State is {state['status']}. Complete storyboard and Muse prompt approval for plan revision {revision} first."
            )
        if state["status"] == "blocked":
            recovery = state.get("engine", {}).get("runtime_block", {})
            if recovery.get("at") != state.get("updated_at") or recovery.get("blockers_hash") != digest(state["blockers"]):
                raise PipelineError("The Skill has blocked this episode. Resolve the recorded production blockers before continuing.")
        plan = _object(paths.working("scene_plan.json"))
        _validate_script(paths, mode="audio_first")
        if plan["plan_revision"] != revision:
            raise PipelineError("scene_plan.json and production_state.json revisions differ. Reconcile approvals.")
        normalized = _normalize_audio_first_plan(plan)
        resolve_repo(paths.root, plan["source_audio"]["path"])
        for scene in normalized["scenes"]:
            for key in ("clip_path", "character_path", "background_path"):
                if scene[key] is not None:
                    resolve_repo(paths.root, scene[key])
            for ref in scene.get("reference_assets", []):
                resolve_repo(paths.root, ref)
        plan_path = paths.working("edit_plan.json")
        edit = _object(plan_path) if plan_path.is_file() else _default_audio_first_edit(plan)
        _validate_edit(paths, normalized, edit, False)
        if state["expected_clips"] != [scene["scene_id"] for scene in normalized["scenes"]]:
            raise PipelineError("production_state.expected_clips must match the approved scene IDs in scene_plan order")
        return EpisodeData(normalized, edit, state, production_mode="audio_first")

    if state.get("approved_script_revision") != revision:
        raise PipelineError(f"State is {state['status']}. Approve script revision {revision} in the Skill before generating audio.")
    if not voice_only and (state["status"] not in READY_STATES or state.get("approved_prompt_revision") != revision):
        raise PipelineError(f"State is {state['status']}. Complete storyboard/Muse prompt approval for revision {revision} in the Skill.")
    if state["status"] == "blocked":
        recovery = state.get("engine", {}).get("runtime_block", {})
        if recovery.get("at") != state.get("updated_at") or recovery.get("blockers_hash") != digest(state["blockers"]):
            raise PipelineError("The Skill has blocked this episode. Resolve the recorded production blockers before continuing.")
    script = _object(paths.working("script.json"))
    _validate_script(paths, mode="script_first")
    if script["script_revision"] != revision:
        raise PipelineError("script.json and production_state.json revisions differ. Resume the Skill and reconcile approvals.")
    for scene in script["scenes"]:
        for key in ("clip_path", "character_path", "background_path", "cover_path"):
            if scene[key] is not None:
                resolve_repo(paths.root, scene[key])
    plan_path = paths.working("edit_plan.json")
    edit = _object(plan_path) if not voice_only or plan_path.exists() else {}
    if edit:
        _validate_edit(paths, script, edit, voice_only)
    elif not voice_only:
        raise PipelineError("edit_plan.json is empty")
    if not voice_only and state["expected_clips"] != [scene["scene_id"] for scene in script["scenes"]]:
        raise PipelineError("production_state.expected_clips must match the approved scene IDs in script order")
    return EpisodeData(script, edit, state, production_mode="script_first")


def _validate_edit(paths: EpisodePaths, script: dict, edit: dict, voice_only: bool) -> None:
    if type(edit.get("schema_version")) is not int or edit["schema_version"] != 1 or edit.get("script_revision") != script["script_revision"]:
        raise PipelineError("edit_plan.json schema version or approved script revision does not match")
    for key in ("voice", "music", "export"):
        if key in edit and not isinstance(edit[key], dict):
            raise PipelineError(f"edit_plan.{key} must be an object")
    voice = edit.get("voice", {})
    for key in ("path", "timing_path"):
        if voice.get(key) is not None:
            resolve_repo(paths.root, voice[key])
    if voice_only:
        return
    if edit.get("timing_status") not in ("estimated", "measured"):
        raise PipelineError("edit_plan.timing_status must be estimated or measured")
    rows = edit.get("timeline")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise PipelineError("edit_plan.timeline must be a list of scene objects")
    if [row.get("scene_id") for row in rows] != [scene["scene_id"] for scene in script["scenes"]]:
        raise PipelineError("edit_plan.timeline IDs must match script scene order")
    for row, scene in zip(rows, script["scenes"], strict=True):
        if row.get("clip_path") != scene["clip_path"]:
            raise PipelineError(f"{scene['scene_id']}: edit plan clip_path differs from the approved script")
