"""UTF-8 artifact storage and content fingerprints."""

import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path


class PipelineError(Exception):
    """An actionable production error."""


def read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"), parse_constant=_reject_constant)
    except (OSError, ValueError) as exc:
        raise PipelineError(f"Cannot read {path}: {exc}") from exc


def _reject_constant(value: str):
    raise ValueError(f"Non-finite JSON value: {value}")


def write_json(path: Path, value) -> None:
    write_text(path, json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n")


def write_text(path: Path, value: str) -> None:
    with temporary_output(path, allow_empty=True) as temporary:
        temporary.write_text(value, encoding="utf-8", newline="\n")


@contextmanager
def temporary_output(path: Path, *, allow_empty: bool = False):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=".tmp-", suffix=path.suffix, dir=path.parent)
    os.close(fd)
    temporary = Path(name)
    try:
        yield temporary
        if not temporary.is_file() or (not allow_empty and temporary.stat().st_size == 0):
            raise PipelineError(f"Output is empty: {path}")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def digest(value) -> str:
    raw = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()
