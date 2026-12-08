"""Command-line interface for independent stages and the full pipeline."""

import argparse
import logging
import sys
from pathlib import Path

from .audio_analysis import analyze_audio
from .config import load_settings
from .io_utils import PipelineError
from .logging_utils import configure_logging
from .media_utils import Media
from .models import load_episode
from .paths import EpisodePaths, repository_root
from .pipeline import PRODUCTION, PRODUCTION_AUDIO_FIRST, Production, run_preflight
from .state import episode_lock


def parse_args(argv=None, default_stage=None):
    parser = argparse.ArgumentParser(description="Penguin Book Video: dual-mode (Script-first & Audio-first) production engine.")
    parser.add_argument("--stage", choices=(*PRODUCTION, "analyze-audio", "prepare-audio", "post-production", "export"),
                        default=default_stage or "post-production")
    parser.add_argument("--book", "--project", dest="book", help="Existing lowercase project/book slug, e.g. phuong-phap-simon")
    parser.add_argument("--episode", help="Existing or new episode ID, e.g. episode_001")
    parser.add_argument("--audio", type=Path, help="Source sound file (MP3/WAV/M4A/...) for --stage analyze-audio")
    parser.add_argument("--transcript-path", type=Path, help="Optional user-supplied transcript (.srt/.json/.txt) for analyze-audio")
    parser.add_argument("--whisper-model", help="Local Whisper model size for analyze-audio (default from config)")
    parser.add_argument("--language", help="Language hint for local ASR (e.g. vi, en)")
    parser.add_argument("--asr-backend", choices=("auto", "faster-whisper", "whisper", "none"), default="auto",
                        help="Local ASR engine selection for analyze-audio")
    parser.add_argument("--muse-max-s", type=float, help="Optional confirmed Muse clip max duration (seconds) for scene window hints")
    parser.add_argument("--review-mode", choices=("quality", "fast"), default="quality",
                        help="Checkpoint mode when initializing a MODE B audio-first episode")
    parser.add_argument("--preview", action="store_true", help="Render a smaller draft for iteration")
    parser.add_argument("--resume", action="store_true", help="Reuse verified outputs when input and artifact hashes match")
    parser.add_argument("--force", action="store_true", help="Recompute stages and voice segment caches")
    parser.add_argument("--dry-run", action="store_true", help="Show planned steps and validate readiness without writes or media processing")
    parser.add_argument("--verbose", action="store_true", help="Enable verbose logging")
    parser.add_argument("--config", type=Path, help="JSON settings overrides")
    parser.add_argument("--root", type=Path, help="Repository path (auto-detected when omitted)")
    parser.add_argument("--confirm-clips", action="store_true", help="Confirm current Muse clips were generated from the approved revision")
    parser.add_argument("--approve-final", action="store_true", help="Release the exact reviewed full-resolution draft in Quality Mode")
    parser.add_argument("--reviewed", action="store_true", help="Confirm visual, audio, source and commercial rights review in Fast Mode")
    parser.add_argument("--review-id", help="Identifier in qc_report.json for the full draft you reviewed")
    parser.add_argument("--overwrite-approved", action="store_true", help="Explicitly allow replacing an existing approved package during export")
    options = parser.parse_args(argv)
    if bool(options.book) != bool(options.episode) or (options.stage != "check-assets" and not options.book):
        parser.error("--book/--project and --episode must be provided together for episode stages")
    if options.stage == "analyze-audio" and not options.audio:
        parser.error("--audio is required for --stage analyze-audio")
    if options.stage != "export" and (options.approve_final or options.reviewed or options.review_id or options.overwrite_approved):
        parser.error("Review and replacement flags apply only to --stage export")
    if options.stage == "export" and options.preview:
        parser.error("Export requires a full-resolution reviewed draft")
    return options


def main(argv=None, *, default_stage=None) -> int:
    options = parse_args(argv, default_stage)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    configure_logging(options.verbose)
    log = logging.getLogger(__name__)
    try:
        root = options.root.resolve() if options.root else repository_root()
        settings = load_settings(root, options.config)
        if not options.book:
            if options.dry_run:
                print("DRY RUN: inspect the local environment and inventory original assets.")
            else:
                run_preflight(root, settings, Media(settings, root))
            return 0
        paths = EpisodePaths(root, options.book, options.episode, settings["paths"]["workspace"], settings["paths"]["output"])
        if options.stage == "analyze-audio":
            if options.dry_run:
                print(f"DRY RUN: analyze audio {options.audio} -> {paths.directory}")
                return 0
            paths.directory.mkdir(parents=True, exist_ok=True)
            settings = load_settings(root, options.config, paths.working("video_settings.json"))
            with episode_lock(paths):
                analysis = analyze_audio(
                    paths,
                    options.audio,
                    settings,
                    Media(settings, root),
                    transcript_path=options.transcript_path,
                    backend=options.asr_backend,
                    whisper_model=options.whisper_model,
                    language=options.language,
                    muse_max_s=options.muse_max_s,
                    review_mode=options.review_mode,
                )
            tx = analysis["measured"]["transcript"]
            log.info(
                "Analyzed %s (%.3fs, acoustic=%s, transcript=%s)",
                analysis["source_audio"]["path"],
                analysis["measured"]["duration_s"],
                analysis["measured"]["acoustic_backend"],
                tx["status"],
            )
            return 0
        if not paths.directory.is_dir():
            raise PipelineError(f"Episode folder does not exist: {paths.directory}")
        settings = load_settings(root, options.config, paths.working("video_settings.json"))
        if options.dry_run:
            data = load_episode(paths, voice_only=options.stage == "voiceover")
            seq = PRODUCTION_AUDIO_FIRST if data.production_mode == "audio_first" else PRODUCTION
            stages = seq if options.stage == "post-production" else (options.stage,)
            print(f"DRY RUN ({data.production_mode}): {paths.directory} | {' -> '.join(stages)}")
            return 0
        # Read-only gates run before taking the lock or creating production artifacts.
        load_episode(paths, voice_only=options.stage == "voiceover")
        with episode_lock(paths):
            data = load_episode(paths, voice_only=options.stage == "voiceover")
            Production(paths, data, settings, Media(settings, root), options).run()
        return 0
    except (PipelineError, OSError, ImportError) as exc:
        log.error("%s", exc)
        return 1
    except KeyboardInterrupt:
        log.warning("Interrupted. Use --resume to continue from verified checkpoints.")
        return 130
