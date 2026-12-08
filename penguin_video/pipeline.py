"""Orchestrate preflight, production checkpoints and release."""

import logging
import os
import shutil
from pathlib import Path

from . import __version__
from .assets import inspect_assets, inspect_image, save_asset_report
from .audio import mix_audio, mix_audio_master
from .audio_analysis import prepare_master_audio
from .clips import clip_files, inspect_clips
from .io_utils import PipelineError, digest, read_json, sha256, write_json
from .models import load_state
from .paths import relative, resolve_repo, writable_path
from .qc import AUDIO_FIRST_FILES, CREATIVE_FILES, quality_check
from .render import render_video
from .state import Checkpoints, dependency_hashes, fingerprint, now
from .subtitles import find_font, generate_subtitles
from .timeline import build_timeline
from .voiceover import generate_voice

LOG = logging.getLogger(__name__)
PACKAGE = Path(__file__).resolve().parent
PRODUCTION = ("check-assets", "probe-clips", "voiceover", "timeline", "subtitles", "mix-audio", "render", "qc")
PRODUCTION_AUDIO_FIRST = ("check-assets", "probe-clips", "prepare-audio", "timeline", "subtitles", "mix-audio", "render", "qc")
STAGE_SETTINGS = {
    "check-assets": ("subtitles",), "probe-clips": (), "voiceover": ("voice", "audio", "video"),
    "prepare-audio": ("audio", "audio_first", "video"),
    "timeline": ("timeline", "video", "audio"), "subtitles": ("subtitles", "video"),
    "mix-audio": ("audio",), "render": ("video", "audio", "subtitles"), "qc": ("video", "audio", "subtitles"),
}
UPSTREAM = {
    "timeline": ("probe-clips", "voiceover"), "subtitles": ("timeline",),
    "mix-audio": ("timeline",), "render": ("timeline", "subtitles", "mix-audio"), "qc": ("render",),
}
UPSTREAM_AUDIO_FIRST = {
    "timeline": ("probe-clips", "prepare-audio"), "subtitles": ("timeline", "prepare-audio"),
    "mix-audio": ("timeline", "prepare-audio"), "render": ("timeline", "subtitles", "mix-audio"), "qc": ("render",),
}


def _asset_files(paths, values) -> list[Path]:
    if isinstance(values, dict):
        return [file for key, value in values.items() for file in (
            [resolve_repo(paths.root, value)] if (key == "path" or key.endswith("_path")) and isinstance(value, str)
            else _asset_files(paths, value)
        )]
    if isinstance(values, list):
        return [file for value in values for file in _asset_files(paths, value)]
    return []


def _tool_keys(media) -> dict:
    keys = {}
    for name, value in media.executables.items():
        if value:
            executable = Path(value)
            stat = executable.stat()
            keys[name] = [str(executable), stat.st_size, stat.st_mtime_ns]
    return keys


def _engine_key() -> str:
    return digest({path.name: sha256(path) for path in PACKAGE.glob("*.py")})


def _font_keys(paths, settings) -> dict:
    font = find_font(settings, paths.root)
    folder = resolve_repo(paths.root, settings["subtitles"]["font_dir"])
    fonts = sorted(folder.glob("*")) if folder.is_dir() else []
    keys = {path.name: sha256(path) for path in fonts if path.is_file() and path.suffix.lower() in {".ttf", ".otf", ".ttc", ".otc"}}
    if font:
        keys[str(font)] = sha256(font)
    return keys


def _snapshot(paths, data, settings, media) -> str:
    is_audio_first = data.production_mode == "audio_first"
    plan_name = "scene_plan.json" if is_audio_first else "script.json"
    creative = AUDIO_FIRST_FILES if is_audio_first else CREATIVE_FILES
    files = [paths.working(name) for name in (plan_name, "edit_plan.json", *creative)]
    if is_audio_first:
        files.append(paths.working("transcript.srt"))
    files.extend(clip_files(paths))
    files.extend(_asset_files(paths, data.edit))
    files.extend(_asset_files(paths, data.scenes))
    if is_audio_first and data.script.get("source_audio", {}).get("path"):
        files.append(resolve_repo(paths.root, data.script["source_audio"]["path"]))
    return fingerprint(paths, files, {"settings": settings, "tools": _tool_keys(media), "fonts": _font_keys(paths, settings),
                                      "version": __version__, "engine_code": _engine_key(),
                                      "revision": data.script["script_revision"], "mode": data.state["mode"],
                                      "production_mode": data.production_mode})


def _provider_is_edge(data, settings) -> bool:
    if data.production_mode == "audio_first":
        return False
    plan = data.edit.get("voice", {})
    return not plan.get("path") and (plan.get("provider") or settings["voice"]["provider"]) in ("edge", "edge-tts", "edge_tts")


def run_preflight(root, settings, media, *, paths=None, data=None):
    if paths is None:
        folder = writable_path(root, settings["paths"]["reports"])
        report = inspect_assets(root, settings, media)
    else:
        # Canonical library shortages outside this episode are reported as warnings.
        report = inspect_assets(root, settings, media, required=False)
        folder = paths.working("previews/preflight")
        for scene in data.scenes:
            for key in ("background_path", "character_path"):
                if scene[key]:
                    inspect_image(resolve_repo(root, scene[key]))
        if _provider_is_edge(data, settings) and "edge-tts" not in report["versions"]:
            raise PipelineError("Edge TTS is unavailable. Install requirements.txt or configure an external recording.")
    save_asset_report(folder, report)
    failures = [f"{row['name']}: {row['detail']}" for row in report["checks"] if row["status"] == "FAIL"]
    if failures:
        raise PipelineError(f"Preflight failed ({folder / 'asset_report.md'}):\n" + "\n".join(failures))
    LOG.info("Preflight %s (%d warnings)", folder / "asset_report.md",
             sum(row["status"] == "WARNING" for row in report["checks"]))


class Production:
    """Run each stage against its immediate dependencies and record verified artifacts."""

    def __init__(self, paths, data, settings, media, options):
        self.paths = paths
        self.data = data
        self.settings = settings
        self.media = media
        self.options = options
        self.is_audio_first = data.production_mode == "audio_first"
        self.checkpoints = Checkpoints(paths, data, reuse=options.resume and not options.force and settings["cache"]["enabled"])
        self.base = {"version": __version__, "engine_code": _engine_key(),
                     "tools": _tool_keys(media), "revision": data.script["script_revision"],
                     "production_mode": data.production_mode}
        self.plan_file = paths.working("scene_plan.json" if self.is_audio_first else "script.json")
        self.manifest = paths.working("clip_manifest.json")
        self.timeline = paths.working("edit_timeline.json" if self.is_audio_first else "timeline.json")
        self.timing = paths.working("audio/master_timings.json" if self.is_audio_first else "audio/voiceover_timestamps.json")
        self.voice_wav = paths.working("audio/master_audio.wav" if self.is_audio_first else "audio/voiceover.wav")
        self.srt = paths.working("subtitles/subtitles.srt")
        self.ass = paths.working("subtitles/subtitles.ass")
        self.mixed = paths.working("audio/final_audio.wav")
        self.draft = paths.working("renders/preview.mp4" if options.preview else "renders/draft.mp4")
        self.qc = paths.working("qc_report.json")
        self.qc_md = paths.working("quality_report.md" if self.is_audio_first else "qc_report.md")
        self.final_target = paths.final_audio_first if self.is_audio_first else paths.final

    def _context(self, stage):
        ordinary = stage.removesuffix("-preview")
        settings = {key: self.settings[key] for key in STAGE_SETTINGS[ordinary]}
        if stage.endswith("-preview"):
            settings["preview"] = self.settings["preview"]
        if "subtitles" in settings:
            settings["font_hashes"] = _font_keys(self.paths, self.settings)
        return digest([self.base, settings])

    def _run(self, stage, files, values, artifacts, action, **options) -> bool:
        context = self._context(stage)
        dependencies = dependency_hashes(self.paths, files)
        signature = digest([context, values, dependencies])
        executed = self.checkpoints.run(stage, signature, dependencies, context, artifacts, action, **options)
        LOG.info("%s %s", stage, "verified" if executed else "reused (matching input and artifact hashes)")
        return executed

    def _require(self, stage: str, seen=None) -> None:
        if seen is None:
            seen = set()
        if stage in seen:
            return
        record = self.checkpoints.stages.get(stage)
        dependencies = record.get("dependency_hashes", {}) if record else {}
        if (not record or not self.checkpoints.verify(record) or record.get("context") != self._context(stage)
                or dependencies != dependency_hashes(self.paths, [resolve_repo(self.paths.root, name) for name in dependencies])):
            raise PipelineError(f"Missing or changed {stage} artifacts. Run --stage post-production --resume first.")
        if stage == "probe-clips" and set(dependencies) != {relative(self.paths.root, file) for file in clip_files(self.paths)} | {
                relative(self.paths.root, self.plan_file), relative(self.paths.root, self.paths.working("edit_plan.json"))}:
            raise PipelineError("The clip inventory changed. Run --stage post-production --resume.")
        ordinary = stage.removesuffix("-preview")
        seen.add(stage)
        upstream_map = UPSTREAM_AUDIO_FIRST if self.is_audio_first else UPSTREAM
        for upstream in upstream_map.get(ordinary, ()):
            self._require("render-preview" if stage == "qc-preview" and upstream == "render" else upstream, seen)

    def _need(self, path):
        if not path.is_file():
            raise PipelineError(f"Missing {path}. Run its stage or --stage post-production --resume.")
        return read_json(path)

    def check_assets(self):
        asset_folders = [resolve_repo(self.paths.root, f"assets/{kind}") for kind in ("character", "backgrounds", "music", "sfx")]
        asset_files = [file for folder in asset_folders if folder.is_dir() for file in folder.iterdir()
                       if file.is_file() and not file.name.startswith(".") and file.resolve().is_relative_to(self.paths.root)]
        reports = [self.paths.working(f"previews/preflight/{name}") for name in ("asset_manifest.json", "asset_report.md")]
        dependencies = [*asset_files, *_asset_files(self.paths, self.data.scenes)]
        values = {"font": _font_keys(self.paths, self.settings), "edge": _provider_is_edge(self.data, self.settings),
                  "versions": __version__}
        self._run("check-assets", dependencies, values, reports,
                  lambda: run_preflight(self.paths.root, self.settings, self.media, paths=self.paths, data=self.data))

    def probe_clips(self):
        clips = clip_files(self.paths)
        artifacts = [self.manifest, *(self.paths.working(f"previews/clips/{scene['scene_id']}.png") for scene in self.data.scenes)]

        def action():
            manifest = inspect_clips(self.paths, self.data, self.media, confirm=self.options.confirm_clips)
            self.checkpoints.save(received_clips=[row["scene_id"] for row in manifest["clips"]],
                                  status=self.data.state["status"] if not manifest["errors"] else "needs_clips")
            if manifest["errors"]:
                raise PipelineError("\n".join(manifest["errors"]))
            if manifest["unconfirmed"] and self.options.stage != "probe-clips":
                raise PipelineError("Confirm these clips were made for the current approved revision using --confirm-clips: "
                                    + ", ".join(manifest["unconfirmed"]))

        if self.options.confirm_clips and self.manifest.is_file() and self._need(self.manifest).get("unconfirmed"):
            self.checkpoints.stages.pop("probe-clips", None)
        self._run("probe-clips", [*clips, self.plan_file, self.paths.working("edit_plan.json")],
                  self.data.scenes, artifacts, action)
        manifest = self._need(self.manifest)
        if manifest["unconfirmed"] and self.options.stage != "probe-clips":
            raise PipelineError("Muse clip provenance is pending. Run again with --confirm-clips after checking the revision.")
        if manifest["unconfirmed"]:
            LOG.warning("Provenance pending for %s. Inspect previews/clips/ and use --confirm-clips.", ", ".join(manifest["unconfirmed"]))
        self.checkpoints.engine.setdefault("warnings", {})["probe-clips"] = manifest["warnings"]
        self.checkpoints.save()

    def voiceover(self):
        if self.is_audio_first:
            raise PipelineError("MODE B (audio_first) preserves the original sound as master clock; use --stage prepare-audio instead of voiceover.")
        plan = self.data.edit.get("voice", {})
        files = [self.paths.working("script.json"), *_asset_files(self.paths, plan)]
        files.append(self.paths.working("edit_plan.json"))
        values = [plan, self.settings["voice"], self.settings["audio"]["sample_rate"],
                  self.settings["video"]["target_min_s"], self.settings["video"]["target_max_s"],
                  [{key: scene[key] for key in ("scene_id", "narration", "pause_ms", "target_duration_s")} for scene in self.data.scenes]]
        self._run("voiceover", files, values, [self.timing, self.voice_wav, self.paths.working("audio/voiceover.mp3")],
                  lambda: generate_voice(self.paths, self.data, self.settings, self.media, force=self.options.force))
        timings = self._need(self.timing)
        LOG.info("Narration measured at %.3fs", timings["duration_s"])
        for warning in timings.get("warnings", []):
            LOG.warning(warning)
        self.checkpoints.engine.setdefault("warnings", {})["voiceover"] = timings.get("warnings", [])
        self.checkpoints.save()

    def prepare_audio(self):
        if not self.is_audio_first:
            raise PipelineError("--stage prepare-audio applies only to MODE B (audio_first) episodes.")
        source_audio = resolve_repo(self.paths.root, self.data.script["source_audio"]["path"])
        files = [self.plan_file, self.paths.working("edit_plan.json"), source_audio,
                 self.paths.working("audio_analysis.json"), self.paths.working("transcript.srt")]
        values = [self.settings["audio"]["sample_rate"], self.settings["audio_first"],
                  [{key: scene[key] for key in ("scene_id", "start_s", "end_s", "required_duration_s")} for scene in self.data.scenes]]
        self._run("prepare-audio", files, values, [self.timing, self.voice_wav],
                  lambda: prepare_master_audio(self.paths, self.data, self.settings, self.media))
        timings = self._need(self.timing)
        LOG.info("Master audio measured at %.3fs", timings["duration_s"])
        for warning in timings.get("warnings", []):
            LOG.warning(warning)
        self.checkpoints.engine.setdefault("warnings", {})["prepare-audio"] = timings.get("warnings", [])
        self.checkpoints.save()

    def build_timeline(self):
        self._require("probe-clips")
        self._require("prepare-audio" if self.is_audio_first else "voiceover")
        files = [self.manifest, self.timing, self.plan_file, self.paths.working("edit_plan.json"),
                 *_asset_files(self.paths, self.data.edit), *_asset_files(self.paths, self.data.scenes)]
        values = [self.settings[key] for key in ("timeline", "video", "audio")]
        self._run("timeline", files, values, [self.timeline], lambda: write_json(self.timeline, build_timeline(
            self.paths, self.data, self._need(self.manifest), self._need(self.timing), self.settings, self.media)))

    def subtitles(self):
        self._require("timeline")
        self._require("prepare-audio" if self.is_audio_first else "voiceover")
        report = self.paths.working("subtitles/subtitle_report.json")
        self._run("subtitles", [self.timeline, self.timing], [self.settings["subtitles"], self.settings["video"], _font_keys(self.paths, self.settings)],
                  [self.srt, self.ass, report], lambda: write_json(report, generate_subtitles(
                      self.paths, self.data, self._need(self.timeline), self._need(self.timing), self.settings)),
                  allow_empty=[self.srt])

    def mix_audio(self):
        self._require("timeline")
        self._require("prepare-audio" if self.is_audio_first else "voiceover")
        timeline = self._need(self.timeline)
        files = [self.timeline, self.voice_wav, *_asset_files(self.paths, timeline)]
        artifacts = [self.mixed, *(self.paths.working(f"audio/{name}") for name in (
            "audio_report.json", "music_mix.wav", "ambience_mix.wav", "sfx_mix.wav"))]
        values = [self.settings["audio"], self.settings["audio_first"]] if self.is_audio_first else self.settings["audio"]
        action = (lambda: mix_audio_master(self.paths, timeline, self.settings, self.media)) if self.is_audio_first else (
            lambda: mix_audio(self.paths, timeline, self.settings, self.media))
        self._run("mix-audio", files, values, artifacts, action)

    def render(self):
        for stage in ("timeline", "subtitles", "mix-audio"):
            self._require(stage)
        timeline = self._need(self.timeline)
        files = [self.timeline, self.mixed, self.ass, *_asset_files(self.paths, timeline)]
        self._run("render-preview" if self.options.preview else "render", files,
                  [self.settings["video"], self.settings["preview"], self.settings["audio"]["sample_rate"],
                   _font_keys(self.paths, self.settings)], [self.draft], lambda: render_video(
                       self.paths, timeline, self.settings, self.media, preview=self.options.preview))

    def quality_check(self, before: str):
        self._require("render-preview" if self.options.preview else "render")
        creative = AUDIO_FIRST_FILES if self.is_audio_first else CREATIVE_FILES
        files = [self.timeline, self.draft, self.srt, self.ass, *(self.paths.working(name) for name in creative)]
        if self.is_audio_first:
            files.append(self.paths.working("transcript.srt"))
        qc_md = self.qc_md
        publishing = self.paths.working("publishing.md")
        publishing_hash = sha256(publishing) if publishing.is_file() else None

        def action():
            result = quality_check(self.paths, self._need(self.timeline), self.settings, self.media,
                                   self.draft, preview=self.options.preview, input_hash=before)
            if result["technical_status"] != "PASS":
                raise PipelineError(f"Technical QC failed. Read {self.qc_md}.")

        extra = [self.settings["audio_first"]] if self.is_audio_first else []
        self._run("qc-preview" if self.options.preview else "qc", files, [before, self.options.preview, *extra],
                  [self.qc, qc_md], action)
        result = self._need(self.qc)
        if not self._frames_match(result):
            self.checkpoints.stages.pop("qc-preview" if self.options.preview else "qc", None)
            self._run("qc-preview" if self.options.preview else "qc", files, [before, self.options.preview, *extra],
                      [self.qc, qc_md], action)
            result = self._need(self.qc)
        if _snapshot(self.paths, self.data, self.settings, self.media) != before:
            raise PipelineError("Inputs changed while producing or reviewing the draft. Run post-production again.")
        self.checkpoints.engine["review_candidate"] = {
            "input_hash": before, "draft_sha256": result["draft_sha256"], "review_id": result["review_id"],
            "qc_sha256": sha256(self.qc), "qc_md_sha256": sha256(qc_md), "publishing_sha256": publishing_hash,
            "preview": self.options.preview,
        }
        self.checkpoints.engine.setdefault("warnings", {})["qc"] = [
            row["detail"] for row in result["checks"] if row["status"] in {"WARNING", "REVIEW_REQUIRED"}
        ]
        current = load_state(self.paths)
        approval = self.checkpoints.engine.get("final_approval", {})
        completed = self.final_target.is_file() and sha256(self.final_target) == sha256(self.draft) and approval.get("input_hash") == before
        status = "complete" if completed else "awaiting_final_approval" if current["mode"] == "quality" else "editing"
        self.checkpoints.save(status=status)
        LOG.info("Draft %s", self.draft)
        LOG.info("QC %s", self.qc_md)

    def _frames_match(self, report):
        for row in report["frames"]:
            path = resolve_repo(self.paths.root, row["path"], self.paths.previews)
            if not path.is_file() or sha256(path) != row.get("sha256"):
                return False
        return bool(report["frames"])

    def export(self):
        candidate = self.checkpoints.engine.get("review_candidate")
        current = load_state(self.paths)
        mode = current["mode"]
        if not candidate or candidate.get("preview") or not self.draft.is_file() or not self.qc.is_file():
            raise PipelineError("A full-resolution draft and its QC report are required. Run --stage post-production --resume.")
        if mode == "quality" and not self.options.approve_final:
            raise PipelineError("Quality Mode requires --approve-final after you review the full draft and QC checklist.")
        if mode == "fast" and not (self.options.reviewed or self.options.approve_final):
            raise PipelineError("Fast Mode requires confirmed visual, source and rights review. Use --reviewed after review.")
        if not self.options.review_id or self.options.review_id != candidate["review_id"]:
            raise PipelineError("Use --review-id with the identifier of the full draft you reviewed in qc_report.json.")
        ready = "awaiting_final_approval" if mode == "quality" else "editing"
        if current["status"] not in {ready, "complete"}:
            raise PipelineError(f"Episode state {current['status']} blocks export. Complete the required Skill and QC steps.")
        self._require("qc")
        inputs = _snapshot(self.paths, self.data, self.settings, self.media)
        report = self._need(self.qc)
        if (candidate["input_hash"] != inputs or candidate["draft_sha256"] != sha256(self.draft) or
                candidate["qc_sha256"] != sha256(self.qc) or report["technical_status"] != "PASS"
                or not self._frames_match(report)):
            raise PipelineError("Inputs or review artifacts changed. Re-render and review the current full draft before export.")
        final = self.final_target
        packages = [(self.draft, final, candidate["draft_sha256"])]
        if self.is_audio_first:
            qc_dest = f"{relative(self.paths.root, final.parent)}/quality_report.md"
            packages.append((self.qc_md, writable_path(self.paths.root, qc_dest, final.parent), candidate["qc_md_sha256"]))
            if candidate.get("publishing_sha256") and self.paths.working("publishing.md").is_file():
                pub_dest = f"{relative(self.paths.root, final.parent)}/publishing.md"
                packages.append((self.paths.working("publishing.md"), writable_path(self.paths.root, pub_dest, final.parent), candidate["publishing_sha256"]))
        else:
            for filename, suffix, hash_key in (("publishing.md", "publishing", "publishing_sha256"),
                                               ("qc_report.md", "qc_report", "qc_md_sha256")):
                path = f"{relative(self.paths.root, final.parent)}/{self.paths.episode}_{suffix}.md"
                packages.append((self.paths.working(filename), writable_path(self.paths.root, path, final.parent), candidate[hash_key]))
        self.media.decode(self.draft)
        if load_state(self.paths) != current:
            raise PipelineError("Production approvals changed during export. Recheck the Skill state and review candidate.")
        _promote(packages, overwrite=self.options.overwrite_approved)
        self.checkpoints.engine["final_approval"] = {
            "type": "explicit_user_approval" if self.options.approve_final else "fast_mode_review_confirmed",
            "script_revision": self.data.script["script_revision"], "timestamp": now(),
            "sha256": candidate["draft_sha256"], "input_hash": inputs, "review_id": candidate["review_id"],
        }
        self.checkpoints.engine["errors"] = []
        self.checkpoints.save(status="complete", final_path=relative(self.paths.root, final))
        LOG.info("Exported %s", final)

    def run(self):
        stage = self.options.stage
        actions = {"check-assets": self.check_assets, "probe-clips": self.probe_clips,
                   "voiceover": self.voiceover, "prepare-audio": self.prepare_audio,
                   "timeline": self.build_timeline, "subtitles": self.subtitles,
                   "mix-audio": self.mix_audio, "render": self.render, "export": self.export}
        before = _snapshot(self.paths, self.data, self.settings, self.media) if stage in ("post-production", "qc") else None
        active = stage
        sequence = PRODUCTION_AUDIO_FIRST if self.is_audio_first else PRODUCTION
        try:
            if stage == "post-production":
                for active in sequence[:-1]:
                    actions[active]()
                    if active == "probe-clips":
                        self.checkpoints.save(status="editing")
                active = "qc"
                self.quality_check(before)
            elif stage == "qc":
                self.quality_check(before)
            else:
                actions[stage]()
        except (PipelineError, OSError) as exc:
            # Approval and collision errors leave an already-approved export intact.
            self.checkpoints.engine["errors"] = [{"stage": active, "message": str(exc), "at": now()}]
            current = load_state(self.paths)
            if stage == "post-production" and current["status"] not in {"complete", "needs_clips"} and active != "probe-clips":
                self.checkpoints.engine["previous_checkpoint"] = current["status"]
                self.checkpoints.save(status="blocked")
            else:
                self.checkpoints.save()
            raise


def _promote(packages: list, *, overwrite: bool) -> None:
    from tempfile import TemporaryDirectory

    pending = []
    folder = packages[0][1].parent
    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".promote-", dir=folder) as temporary_folder:
        for index, (source, target, expected) in enumerate(packages):
            if sha256(source) != expected:
                raise PipelineError(f"Reviewed artifact changed: {source.name}")
            if target.exists():
                if sha256(target) == expected:
                    continue
                if not overwrite:
                    raise PipelineError(f"Approved output already exists: {target}. Use --overwrite-approved only after approval.")
            temporary = Path(temporary_folder) / str(index)
            shutil.copyfile(source, temporary)
            if sha256(temporary) != expected:
                raise PipelineError(f"Copy differs from the reviewed artifact: {source.name}")
            pending.append((temporary, target, expected))
        for temporary, target, expected in pending:
            if overwrite:
                os.replace(temporary, target)
                continue
            try:
                if os.name == "nt":
                    os.rename(temporary, target)
                else:
                    os.link(temporary, target)
            except FileExistsError as exc:
                if sha256(target) != expected:
                    raise PipelineError(f"Approved output already exists: {target}") from exc
