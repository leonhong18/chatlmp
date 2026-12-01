"""No tracked file names a private machine: absolute home paths (macOS and Linux) and per-user temp folders. Names of
people, accounts and private tools are checked against a list kept outside the repository, never spelled out here.

Paths belong in environment variables (docs/architecture.md "Environment variables"), never in the tree. The
patterns are assembled from parts so this file does not match itself.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import pytest

COMPONENT = "product"  # tests/components.py
REPO = Path(__file__).resolve().parents[1]
PATTERNS = ["/" + "Users/", "/" + "home/"]
# A macOS per-user temp or cache folder (`/var/folders/<2>/<id>/`, the id names the machine's user)
USER_TEMP = "/var/" + r"folders/[\w+-]{2}/[\w+-]{20,}/"
# Claude Code's per-user temp folder (`/tmp/claude-<uid>`, also made inside another temp folder) with a real user id,
# and a temp folder the agent benchmark made on some machine (`/private/tmp/gsb-…`, `gst-…`); docs/agent-bench.json
# stores these as `<tmp>/…` (scripts/agent_bench.py, `portable`)
CLAUDE_TEMP = r"/tmp/" + r"claude-\d|/" + r"claude-\d+/"
BENCH_TEMP = "/private" + r"/tmp/gs[bt]-\w"
FORBIDDEN = re.compile("|".join([*(re.escape(p) for p in PATTERNS), USER_TEMP, CLAUDE_TEMP, BENCH_TEMP]),
                       re.IGNORECASE)
# A plain-text file outside the repository, one word or phrase per line (`#` starts a comment): the names a public
# file must never carry. A line `!<path>` leaves out the tracked files under that path (a folder that is never
# published). The check that reads it is skipped when the variable is unset (docs/testing.md).
WORDS = "CHATLMP_PRIVATE_WORDS"
# Symlinks (CLAUDE.md points at AGENTS.md) are not read; their target is.


def tracked() -> list[str]:
    try:
        out = subprocess.run(["git", "-C", str(REPO), "ls-files", "-z"], capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("not a git checkout")
    return [p for p in out.stdout.decode().split("\0") if p]


def hits_of(pattern: re.Pattern, skip: tuple[str, ...] = ()) -> list[str]:
    hits = []
    for rel in tracked():
        if skip and rel.startswith(skip):
            continue
        p = REPO / rel
        if p.is_symlink() or not p.is_file():
            continue
        data = p.read_bytes()
        if b"\0" in data[:8192]:  # binary (images, fonts)
            continue
        for n, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
            if m := pattern.search(line):
                hits.append(f"{rel}:{n}: {m.group(0)!r}")
    return hits


def test_no_tracked_file_names_a_private_path():
    hits = hits_of(FORBIDDEN)
    assert not hits, f"{len(hits)} private references in tracked files:\n" + "\n".join(hits[:50])


def test_no_tracked_file_carries_a_listed_word():
    path = os.environ.get(WORDS, "").strip()
    if not path:
        pytest.skip(f"{WORDS} is unset: no word list to check against")
    path = Path(path).expanduser().resolve()
    assert REPO not in path.parents, f"{WORDS} must name a file outside the repository, not {path}"
    lines = [w.strip() for w in path.read_text().splitlines() if w.strip() and not w.lstrip().startswith("#")]
    skip = tuple(w[1:].strip() for w in lines if w.startswith("!") and w[1:].strip())
    words = [w for w in lines if not w.startswith("!")]
    assert words, f"{path} lists no word"
    hits = hits_of(re.compile("|".join(re.escape(w) for w in words), re.IGNORECASE), skip)
    assert not hits, f"{len(hits)} listed words in tracked files:\n" + "\n".join(hits[:50])
