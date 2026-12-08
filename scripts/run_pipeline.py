"""Run the post-production stage from any working directory."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from penguin_video.cli import main

if __name__ == "__main__":
    raise SystemExit(main(default_stage="post-production"))
