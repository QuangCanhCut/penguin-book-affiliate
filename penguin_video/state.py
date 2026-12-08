"""Serialized episode checkpoints and verified cache records."""

import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from .io_utils import PipelineError, digest, sha256, write_json
from .models import load_state
from .paths import relative, resolve_repo


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def episode_lock(paths):
    # The OS releases the lock after termination, including interrupted renders.
    with paths.working(".pipeline.lock").open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise PipelineError("An editing process is already working on this episode.") from exc
        else:
            import fcntl
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise PipelineError("An editing process is already working on this episode.") from exc
        yield


def dependency_hashes(paths, files: list[Path]) -> dict:
    return {relative(paths.root, path): sha256(path) if path.is_file() else None for path in files}


def fingerprint(paths, files: list[Path], values) -> str:
    return digest({"values": values, "files": dependency_hashes(paths, files)})


class Checkpoints:
    def __init__(self, paths, data, *, reuse: bool):
        self.paths = paths
        self.original = data.state
        self.reuse = reuse
        self.engine = data.state.get("engine", {}).copy()
        self.stages = self.engine.get("stages", {}).copy()
        self.engine["stages"] = self.stages

    def save(self, **fields) -> None:
        current = load_state(self.paths)
        for key in ("script_revision", "approved_script_revision", "approved_prompt_revision", "mode", "expected_clips"):
            if current.get(key) != self.original.get(key):
                raise PipelineError(f"Production approval data changed during this run ({key}). Run again against the current revision.")
        updated_at = now()
        if fields.get("status") == "blocked":
            self.engine["runtime_block"] = {"at": updated_at, "blockers_hash": digest(current["blockers"])}
        elif fields.get("status") is not None:
            self.engine.pop("runtime_block", None)
        elif previous := self.engine.get("runtime_block"):
            if current["status"] == "blocked" and previous.get("at") == current.get("updated_at"):
                previous["at"] = updated_at
        current.update(fields, engine=self.engine, updated_at=updated_at)
        write_json(self.paths.working("production_state.json"), current)

    def run(self, stage, signature, dependencies, context, artifacts, action, *, allow_empty=()):
        cached = self.stages.get(stage)
        if self.reuse and cached and cached["input_hash"] == signature and self.verify(cached):
            self.engine["last_checkpoint"] = stage
            return False
        self.stages.pop(stage, None)
        action()
        outputs = {}
        for path in artifacts:
            if not path.is_file() or (not path.stat().st_size and path not in allow_empty):
                raise PipelineError(f"Stage {stage} did not produce {path.name}")
            outputs[relative(self.paths.root, path)] = sha256(path)
        for name, previous in dependencies.items():
            path = resolve_repo(self.paths.root, name)
            if (sha256(path) if path.is_file() else None) != previous:
                raise PipelineError(f"{stage} input changed during execution: {name}")
        self.stages[stage] = {"input_hash": signature, "artifact_hashes": outputs,
                              "dependency_hashes": dependencies, "context": context,
                              "script_revision": self.original["script_revision"], "completed_at": now()}
        self.engine.update(last_checkpoint=stage, errors=[])
        self.save()
        return True

    def verify(self, record: dict) -> bool:
        if record.get("script_revision") != self.original["script_revision"]:
            return False
        for value, expected in record.get("artifact_hashes", {}).items():
            path = resolve_repo(self.paths.root, value, self.paths.directory)
            if not path.is_file() or sha256(path) != expected:
                return False
        return bool(record.get("artifact_hashes"))
