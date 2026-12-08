"""Render a single-word dynamic-caption vertical TikTok video from audio + loopable video."""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from penguin_video.io_utils import PipelineError
from penguin_video.loop_production import produce_loop_video
from penguin_video.paths import repository_root


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, help="Repository root (auto-detected if omitted)")
    parser.add_argument("--input-dir", type=Path, required=True, help="Directory containing audio.wav and video.mp4")
    parser.add_argument("--output-dir", type=Path, required=True, help="Output directory for deliverables")
    parser.add_argument("--work-dir", type=Path, help="Workspace directory for preview stills")
    parser.add_argument("--whisper-model", default="medium", help="faster-whisper model size (default: medium)")
    parser.add_argument("--language", help="Optional language code (auto-detected if omitted)")
    parser.add_argument("--word-timestamps", type=Path, help="Optional verified word_timestamps.json to skip re-ASR")
    parser.add_argument("--y-ratio", type=float, default=0.445, help="Vertical caption center ratio (default: 0.445)")
    args = parser.parse_args(argv)

    root = args.root.resolve() if args.root else repository_root()
    input_dir = args.input_dir if args.input_dir.is_absolute() else root / args.input_dir
    output_dir = args.output_dir if args.output_dir.is_absolute() else root / args.output_dir
    work_dir = (args.work_dir if args.work_dir.is_absolute() else root / args.work_dir) if args.work_dir else None
    wt_path = (args.word_timestamps if args.word_timestamps.is_absolute() else root / args.word_timestamps) if args.word_timestamps else None

    try:
        result = produce_loop_video(
            root,
            input_dir,
            output_dir,
            work_dir=work_dir,
            whisper_model=args.whisper_model,
            language=args.language,
            word_timestamps_path=wt_path,
            y_ratio=args.y_ratio,
        )
    except (PipelineError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(f"FINAL_VIDEO: {result['final_video']}")
    print(f"WORDS: {result['word_count']} | LANG: {result['asr_info'].get('language')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
