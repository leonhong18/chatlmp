"""Atomic file writes shared by the result store and the constraint library: write a temporary file in the same
folder, flush it, rename it into place and flush the folder, so a reader sees the old file or the new one, never a
torn one (backcast/store.py explains the crash-safety argument)."""
from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from chatlmp.agent import testhooks  # test-only pause points (docs/guide/markets.md, "Hardening")


def _fsync_dir(folder: Path) -> None:
    try:
        fd = os.open(folder, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def write_atomic(p: str | Path, write: Callable[[Path], Any], durable: bool = True) -> None:
    """Write `p` through a temporary file in the same folder, then rename it into place: a reader sees the old file
    or the new one, never a torn one. `write(tmp)` writes the whole file at `tmp` (for example `df.to_parquet`).
    With `durable`, the file and its folder are flushed to disk, so a power loss after the call keeps the new file."""
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        write(tmp)
        if durable:
            with open(tmp, "rb") as fh:
                os.fsync(fh.fileno())
        testhooks.at(f"markets.replace.{p.name}")
        os.replace(tmp, p)
        if durable:
            _fsync_dir(p.parent)
    finally:
        tmp.unlink(missing_ok=True)


def write_json(p: str | Path, obj: Any, durable: bool = True) -> None:
    """Write JSON atomically (progress files, the constraint library)."""
    text = json.dumps(obj, indent=1, sort_keys=True, default=str)
    write_atomic(p, lambda t: t.write_text(text), durable=durable)
