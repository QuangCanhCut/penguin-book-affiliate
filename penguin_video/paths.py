"""Repository discovery and portable, confined contract paths."""

import re
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from .io_utils import PipelineError


def repository_root(start: Path | None = None) -> Path:
    start = (start or Path(__file__)).resolve()
    for folder in (start, *start.parents):
        if all((folder / name).is_dir() for name in ("assets", "input_books", "workspace", "output_videos")):
            return folder
        # Empty tracked-by-convention working directories may be absent in a fresh checkout.
        if (folder / "config/video_settings.json").is_file() and (folder / "penguin_video").is_dir():
            return folder
    raise PipelineError(f"Could not locate the Penguin repository above {start}")


def resolve_repo(root: Path, value: str, within: Path | None = None) -> Path:
    if not isinstance(value, str) or not value or any(ord(char) < 32 for char in value):
        raise PipelineError(f"Invalid repository path: {value!r}")
    portable = value.replace("\\", "/")
    parts = portable.split("/")
    windows = PureWindowsPath(value)
    if windows.drive or any(part in ("", ".", "..") or ":" in part for part in parts):
        raise PipelineError(f"Expected a repository-relative path: {value}")
    path = root.joinpath(*parts).resolve()
    if not path.is_relative_to(root.resolve()) or (within and not path.is_relative_to(within.resolve())):
        raise PipelineError(f"Path outside its allowed directory: {value}")
    return path


def relative(root: Path, path: Path) -> str:
    return path.resolve().relative_to(root.resolve()).as_posix()


def writable_path(root: Path, value: str, within: Path | None = None) -> Path:
    resolved = resolve_repo(root, value, within)
    destination = root.resolve().joinpath(*value.replace("\\", "/").split("/"))
    if destination != resolved:
        raise PipelineError(f"Production destination is redirected by a symlink or junction: {value}")
    return destination


@dataclass(frozen=True)
class EpisodePaths:
    root: Path
    book: str
    episode: str
    workspace: str = "workspace"
    output: str = "output_videos"

    def __post_init__(self):
        if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", self.book):
            raise PipelineError("--book must be a lowercase ASCII slug such as phuong-phap-simon")
        if not re.fullmatch(r"episode_[0-9]{3,}", self.episode):
            raise PipelineError("--episode must look like episode_001")

    @property
    def directory(self) -> Path:
        area = writable_path(self.root, self.workspace)
        return writable_path(self.root, f"{self.workspace}/{self.book}/{self.episode}", area)

    @property
    def clips(self) -> Path:
        return self.working("clips")

    @property
    def audio(self) -> Path:
        return self.working("audio")

    @property
    def subtitles(self) -> Path:
        return self.working("subtitles")

    @property
    def renders(self) -> Path:
        return self.working("renders")

    @property
    def previews(self) -> Path:
        return self.working("previews")

    def working(self, name: str) -> Path:
        return writable_path(self.root, f"{relative(self.root, self.directory)}/{name}", self.directory)

    @property
    def final(self) -> Path:
        area = writable_path(self.root, self.output)
        return writable_path(self.root, f"{self.output}/{self.book}/{self.episode}_final.mp4", area)

    @property
    def final_audio_first(self) -> Path:
        area = writable_path(self.root, self.output)
        return writable_path(self.root, f"{self.output}/{self.book}/{self.episode}/final_video.mp4", area)
