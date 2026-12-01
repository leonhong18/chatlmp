"""Where agent artefacts live: snapshots, the result cache and runs.

Public cases write under $CHATLMP_DATA. An uploaded (possibly licensed) model keeps everything derived
from it under its own upload directory, so it never enters the shared cache and is deleted with the upload.
"""
from __future__ import annotations

import errno
import fcntl
import json
import os
import re
import secrets
import stat
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

import numpy as np

from .. import brand
from ..config import DATA
from . import testhooks
from .errors import AgentError
from .hashing import canonical


def is_upload(case_id: str) -> bool:
    from ..cases.uploads import PREFIX

    return case_id.startswith(PREFIX)


def agent_root() -> Path:
    """Where artefacts of public cases go: $CHATLMP_DATA, or $CHATLMP_AGENT_DATA (tests use a temp dir)."""
    from ..config import env_path

    return env_path("CHATLMP_AGENT_DATA") or DATA  # `~` is the home directory, as in CHATLMP_DATA


def root_for(case_id: str | None) -> Path:
    """The storage root for artefacts derived from `case_id`."""
    if case_id and is_upload(case_id):
        from ..cases.uploads import PREFIX, upload_path

        return upload_path(case_id[len(PREFIX):]) / "agent"
    return agent_root()


def runs_dir(case_id: str | None = None) -> Path:
    return root_for(case_id) / "runs"


def all_run_dirs() -> list[Path]:
    """Every run directory: the shared one and each upload's own."""
    from ..cases.uploads import uploads_dir

    out = [agent_root() / "runs"]
    up = uploads_dir()
    if up.is_dir():
        out += sorted(p / "agent" / "runs" for p in up.iterdir() if (p / "agent" / "runs").is_dir())
    return out


# Ids are never paths: each is checked against its exact format at every entry (CLI, MCP and API all come through here).
RUN_ID = re.compile(r"^[a-z][a-z0-9]{0,15}-[0-9a-f]{12}$")  # `<prefix>-<hash>` (`jobs.job_id`)
SNAPSHOT_ID = re.compile(r"^[0-9a-f]{12}$")  # a digest of case and edits (`target.Resolved.snapshot_id`)


def _shown(x) -> str:
    """An id as an error message quotes it: short, whatever was given."""
    x = repr(x)
    return x if len(x) <= 60 else f"{x[:40]}…{x[-12:]} ({len(x)} characters)"


def _linked(p: Path, what: str) -> AgentError:
    return AgentError("invalid_input", f"{what} {p.name.removesuffix('.json')} is a link out of the store, not one it "
                      "saved", f"list them with `{brand.COMMAND} runs list`")


def find_run(run_id: str) -> Path:
    if not isinstance(run_id, str) or not RUN_ID.match(run_id):
        raise AgentError("invalid_input", f"{_shown(run_id)} is not a run id (`<prefix>-<hash>`, e.g. n1-3f2a9c01d4e5)",
                         f"list runs with `{brand.COMMAND} jobs list`")
    for d in all_run_dirs():
        p = d / run_id
        if p.is_symlink():
            raise _linked(p, "run")
        if (p / "job.json").is_file():
            return p
    raise AgentError("not_found", f"no run {run_id!r}", f"list runs with `{brand.COMMAND} jobs list`")


def _new_temp(path: Path) -> tuple[int, Path]:
    """A new, uniquely named temp file beside `path`, created exclusively as `mkstemp` does but with mode 0666, so the
    umask decides who may read the file, as for any other of the user's (mkstemp's own 0600 would not)."""
    while True:
        tmp = path.with_name(f".{path.name}.{secrets.token_hex(8)}.tmp")
        try:
            return os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666), tmp
        except FileExistsError:
            continue


def atomic_write(path: Path, text: str) -> None:
    """Write `path` whole: a uniquely named temp file beside it (never one named from the pid alone: the MCP server's
    threads share one), flushed to disk, then renamed into place. An existing file keeps its mode."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = _new_temp(path)
    try:
        with os.fdopen(fd, "w") as fh:
            if path.is_file():
                os.fchmod(fh.fileno(), stat.S_IMODE(path.stat().st_mode))
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        testhooks.at(f"store.replace.{path.name}")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


_NO_FLOCK = {errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOLCK}  # some network mounts (SMB) refuse flock
_LOCAL: dict[str, threading.Lock] = {}  # the fallback there: one lock per folder, within this process
_LOCAL_GUARD = threading.Lock()
_NO_FLOCK_SAID = False


def _local_lock(folder: Path) -> threading.Lock:
    global _NO_FLOCK_SAID
    with _LOCAL_GUARD:
        if not _NO_FLOCK_SAID:  # once, and on stderr: stdout is the CLI's one document or the MCP stream
            _NO_FLOCK_SAID = True
            print(f"{brand.COMMAND}: {folder} does not support flock; its writes are serialised within this process "
                  "only", file=sys.stderr)
        return _LOCAL.setdefault(str(folder.resolve()), threading.Lock())


@contextmanager
def locked(folder: Path):
    """Hold an exclusive advisory lock on `folder` across threads and processes: wrap every read-modify-write of a
    file in it. The lock is on the directory itself, so no lock file is left beside a user's own files. Where the
    filesystem refuses flock, the lock holds within this process only (and says so once)."""
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder, os.O_RDONLY)
    try:
        local = None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except OSError as e:
            if e.errno not in _NO_FLOCK:
                raise
            local = _local_lock(folder)
        if local is None:
            yield
        else:
            with local:
                yield
    finally:
        os.close(fd)  # releases the lock


# ---- snapshots -----------------------------------------------------------------------------------------
def snapshot_id(sid) -> str:
    """`sid` as stored (lower case), or invalid_input when it is not a snapshot id."""
    s = sid.strip().lower() if isinstance(sid, str) else sid
    if not isinstance(s, str) or not SNAPSHOT_ID.match(s):
        raise AgentError("invalid_input", f"{_shown(sid)} is not a snapshot id (12 hex digits, e.g. 7c1e9a2f04b1)",
                         f"list them with `{brand.COMMAND} snapshot list`")
    return s


def snapshot_path(case_id: str, sid: str) -> Path:
    return root_for(case_id) / "snapshots" / f"{snapshot_id(sid)}.json"


def _read_doc(p: Path) -> dict | None:
    try:
        doc = json.loads(p.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    return doc if isinstance(doc, dict) else None


class Saved(dict):
    """A snapshot document exactly as the store holds it; `existing` is True when it was stored before this call, so a
    caller can say that the first label was kept (the attribute is not part of the document)."""
    existing = False


def save_snapshot(doc: dict) -> Saved:
    """Store a snapshot; the same case and edits are the same snapshot, so the first one stored (and its label) stays
    and comes back with `existing` set. A file left torn by an earlier release is written again."""
    p = snapshot_path(doc["case"], doc["id"])
    with locked(p.parent):
        stored = _read_doc(p) if p.exists() else None
        if stored is not None:
            out = Saved(stored)
            out.existing = True
            return out
        atomic_write(p, json.dumps(doc, indent=1))
    return Saved(doc)


def record_source(case_id: str, sid: str, command: str, inputs: dict) -> dict:
    """Note on a stored snapshot the command a run solved on it and that command's other inputs (a tune's best point,
    a sweep scenario, a job's network), so its command line solves what the run solved. The first source stays, as
    the first label does. Returns the stored snapshot."""
    p = snapshot_path(case_id, sid)
    with locked(p.parent):
        doc = _read_doc(p)
        if doc is None:
            raise AgentError("not_found", f"no snapshot {sid!r}", f"list them with `{brand.COMMAND} snapshot list`")
        if not doc.get("source"):
            doc["source"] = {"command": command, "inputs": inputs}
            atomic_write(p, json.dumps(doc, indent=1))
    return doc


def load_snapshot(sid: str) -> dict:
    sid = snapshot_id(sid)
    candidates = [agent_root() / "snapshots" / f"{sid}.json"]
    from ..cases.uploads import uploads_dir

    up = uploads_dir()
    if up.is_dir():
        candidates += [p / "agent" / "snapshots" / f"{sid}.json" for p in up.iterdir()]
    for p in candidates:
        if p.is_symlink():
            raise _linked(p, "snapshot")
        if p.is_file():
            doc = json.loads(p.read_text())
            if not isinstance(doc, dict):
                raise AgentError("invalid_input", f"the store's file for snapshot {sid} is not a snapshot document",
                                 f"list them with `{brand.COMMAND} snapshot list`")
            return doc
    raise AgentError("not_found", f"no snapshot {sid!r}",
                     "create one with `chatlmp snapshot create --case <id> --edit …`, or list them with "
                     "`chatlmp snapshot list`")


def list_snapshots() -> list[dict]:
    from ..cases.uploads import uploads_dir

    dirs = [agent_root() / "snapshots"]
    up = uploads_dir()
    if up.is_dir():
        dirs += [p / "agent" / "snapshots" for p in up.iterdir()]
    out = []
    for d in dirs:
        if d.is_dir():
            for p in d.glob("*.json"):
                if p.is_symlink():  # not a snapshot the store saved (`load_snapshot` refuses it too)
                    continue
                doc = _read_doc(p)
                if doc is not None:
                    out.append(doc)
    return sorted(out, key=lambda s: -s.get("created", 0))


# ---- result cache ---------------------------------------------------------------------------------------
def cache_path(case_id: str, run_hash: str) -> Path:
    return root_for(case_id) / "runs" / "cache" / run_hash[:2] / f"{run_hash}.npz"


def cache_get(case_id: str, run_hash: str):
    from .frame import Frame

    p = cache_path(case_id, run_hash)
    if not p.is_file():
        return None
    try:
        with np.load(p, allow_pickle=False) as z:
            return Frame.from_npz(z)
    except Exception:  # a torn or stale file is a miss, never an error
        return None


def cache_put(case_id: str, run_hash: str, frame) -> None:
    p = cache_path(case_id, run_hash)
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = _new_temp(p)
    try:
        with os.fdopen(fd, "wb") as fh:
            np.savez(fh, **frame.to_npz())
        os.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def dumps(obj) -> str:
    return canonical(obj)
