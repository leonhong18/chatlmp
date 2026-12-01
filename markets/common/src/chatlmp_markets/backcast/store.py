"""The result store: one Parquet file per variant and operating day, written atomically under a lock.

    <root>/<variant>/<YYYY-MM-DD>.parquet      the rows of one day (one row per hour, keyed by `key`)
    <root>/<variant>/.lock                     the variant folder's lock (one per folder, none per day)
    <root>/<variant>.progress.json             a long run's progress (written atomically)

A market package with a layout of its own names its day column and key (`day_col="date"` and `key="he"`, say).

**Crash safety.** A day file is written to a temporary file in the same folder (`.<name>.<pid>.<thread>.tmp`), flushed
to disk, and renamed into place, and the folder is flushed after the rename. A reader therefore sees the old file or
the new one, never a torn one, even when the writer is killed mid-write: the kill leaves at most an orphan temporary
file, which no reader opens (`*.parquet` does not match it) and `sweep()` removes. The lock is an `flock`, which the
kernel releases when its holder dies, so a killed writer never blocks the next one.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
import threading
import time
from collections.abc import Callable, Iterable
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pandas as pd

from chatlmp.agent import testhooks

from .._atomic import write_atomic, write_json


class StoreError(RuntimeError):
    """A store operation that cannot proceed: a bad variant name, a lock not obtained in time, rows without keys."""


_VARIANT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$")
_TMP = re.compile(r"^\.(?P<name>.+)\.(?P<pid>\d+)\.(?P<tid>\d+)\.tmp$")


@contextmanager
def locked(folder: str | Path, timeout: float | None = None):
    """An exclusive lock on a folder's files, between processes and threads, around a read-modify-write. One lock
    file (`.lock`) per folder. `timeout` (seconds) raises StoreError instead of waiting forever."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    with open(folder / ".lock", "a") as fh:
        if timeout is None:
            fcntl.flock(fh, fcntl.LOCK_EX)
        else:
            end = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= end:
                        raise StoreError(f"could not lock {folder} within {timeout} s") from None
                    time.sleep(0.01)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def _alive(pid: int) -> bool:
    if pid == os.getpid():
        return True
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


Finalize = Callable[[dt.date, pd.DataFrame, "pd.DataFrame | None"], pd.DataFrame]


class ResultStore:
    """Back-cast rows of one market, per variant and operating day.

    `day_col` and `key` name the columns that identify a row (the day, as ISO text, and the hour label); `stamp_col`
    the stamp. A day file holds at most one row per key."""

    def __init__(self, root: str | Path, *, day_col: str = "day", key: str = "hour", stamp_col: str = "stamp",
                 lock_timeout: float | None = 600.0):
        self.root = Path(root)
        self.day_col, self.key, self.stamp_col = day_col, key, stamp_col
        self.lock_timeout = lock_timeout

    # ---- layout ----
    def folder(self, variant: str) -> Path:
        if not isinstance(variant, str) or not _VARIANT.match(variant):
            raise StoreError(f"variant name {variant!r}: use letters, digits, '_', '.' or '-'")
        return self.root / variant

    def path(self, variant: str, day: dt.date) -> Path:
        return self.folder(variant) / f"{day.isoformat()}.parquet"

    def progress_path(self, variant: str) -> Path:
        self.folder(variant)
        return self.root / f"{variant}.progress.json"

    def days(self, variant: str) -> list[dt.date]:
        out = []
        for f in sorted(self.folder(variant).glob("*.parquet")):
            try:
                out.append(dt.date.fromisoformat(f.stem))
            except ValueError:
                continue
        return out

    # ---- reading ----
    def read(self, variant: str, day: dt.date) -> pd.DataFrame:
        """Every stored row of one day, whatever its stamp (empty when none)."""
        p = self.path(variant, day)
        return pd.read_parquet(p) if p.exists() else pd.DataFrame()

    def current(self, df: pd.DataFrame, stamp: str | None) -> pd.DataFrame:
        """The rows whose stamp is `stamp` (none when `stamp` is None: a day without inputs has no current rows)."""
        if not len(df) or self.stamp_col not in df or stamp is None:
            return df.iloc[0:0]
        return df[df[self.stamp_col] == stamp]

    def load(self, variant: str, days: Iterable[dt.date] | None = None,
             stamp: Callable[[dt.date], str | None] | None = None) -> pd.DataFrame:
        """Stored rows of a variant (every stored day, or `days`). With `stamp` (day -> current stamp), only the rows
        whose stamp is the current one: what the engine would compute today."""
        want = None if days is None else {d.isoformat() for d in days}
        parts = []
        for f in sorted(self.folder(variant).glob("*.parquet")):
            if want is not None and f.stem not in want:
                continue
            df = pd.read_parquet(f)
            if stamp is not None:
                df = self.current(df, stamp(dt.date.fromisoformat(f.stem)))
            if len(df):
                parts.append(df)
        return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame()

    # ---- writing ----
    def save(self, variant: str, day: dt.date, new: pd.DataFrame, finalize: Finalize | None = None) -> pd.DataFrame:
        """Merge `new` rows into the day file, each a locked read-modify-write: stored rows of any stamp not among the
        new rows' stamps are dropped (they are stale), a new row replaces a stored row of the same key, and rows are
        kept sorted by key. `finalize(day, rows, previous day's rows or None)` then adds columns that need the
        neighbouring day (a day-to-day control); after the save the next day's file, when there is one, is
        finalized again with this day as its previous day. Returns the stored rows."""
        if self.key not in new or self.stamp_col not in new:
            raise StoreError(f"rows to save need the columns {self.key!r} and {self.stamp_col!r}")
        if new[self.stamp_col].isna().any():
            raise StoreError("rows to save need a stamp")
        p = self.path(variant, day)
        with locked(p.parent, self.lock_timeout):
            old = pd.read_parquet(p) if p.exists() else pd.DataFrame()
            if len(old):
                old = old[old[self.stamp_col].isin(set(new[self.stamp_col]))] if self.stamp_col in old else old.iloc[0:0]
            parts = [x for x in (old, new) if len(x)]
            df = pd.concat(parts, ignore_index=True) if len(parts) > 1 else parts[0].reset_index(drop=True)
            df = df.drop_duplicates([self.key], keep="last").sort_values(self.key).reset_index(drop=True)
            if finalize is not None:
                prev_p = self.path(variant, day - dt.timedelta(days=1))
                prev = pd.read_parquet(prev_p) if prev_p.exists() else None
                df = finalize(day, df, prev if prev is not None and len(prev) else None)
            write_atomic(p, df.to_parquet)
            testhooks.at("markets.store.day-written")
            nxt = self.path(variant, day + dt.timedelta(days=1))
            if finalize is not None and nxt.exists():
                n = pd.read_parquet(nxt)
                if len(n):
                    write_atomic(nxt, finalize(day + dt.timedelta(days=1), n, df).to_parquet)
        return df

    def write_progress(self, variant: str, obj: dict) -> None:
        write_json(self.progress_path(variant), obj, durable=False)

    def sweep(self, variant: str | None = None) -> list[Path]:
        """Remove orphan temporary files left by killed writers (their process is gone). Returns what it removed."""
        folders = [self.folder(variant)] if variant else [p for p in self.root.glob("*") if p.is_dir()]
        folders.append(self.root)
        gone = []
        for folder in folders:
            if not folder.is_dir():
                continue
            for f in folder.iterdir():
                m = _TMP.match(f.name)
                if m and not _alive(int(m["pid"])):
                    f.unlink(missing_ok=True)
                    gone.append(f)
        return gone


__all__ = ["ResultStore", "StoreError", "locked", "write_atomic", "write_json"]
