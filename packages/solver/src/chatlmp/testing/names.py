"""The earlier product name's check (legacy.py, docs/architecture.md "Earlier names"), run by each repository over its
own tracked files with its own allowlist: the core's in `tests/test_legacy_names.py`, a plug-in package's in its own
tests. An allowlist maps a file to None when all of it may name the earlier name, or to the pattern of the one passage
that may (the rest of it may not)."""
from __future__ import annotations

import re
import subprocess
from collections.abc import Mapping
from pathlib import Path

# every spelling, also wrapped across a line break inside a comment or quote (`Grid` / `# Studio`)
EARLIER = re.compile(r"grid[\s_#>*/-]*studio", re.I)


def tracked(repo: Path) -> list[str]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=repo, capture_output=True, text=True, check=True).stdout
    return [r for r in out.split("\0") if r]


def hits(repo: Path, allowed: Mapping[str, re.Pattern | None]) -> list[str]:
    """`file:line: match` for every use of the earlier name in a tracked text file outside the allowlist."""
    found = []
    for rel in tracked(repo):
        p = repo / rel
        if p.is_symlink() or not p.is_file():
            continue
        try:
            text = p.read_text()
        except UnicodeDecodeError:
            continue
        if rel in allowed:
            if allowed[rel] is None:
                continue
            text = allowed[rel].sub(lambda m: "\n" * m.group().count("\n"), text)  # keeps the line numbers right
        found += [f"{rel}:{text.count(chr(10), 0, m.start()) + 1}: {m.group()!r}" for m in EARLIER.finditer(text)]
    return found


def dead(repo: Path, allowed: Mapping[str, re.Pattern | None]) -> list[str]:
    """The allowlist entries that no longer match anything (drop them): a missing file, or a passage gone."""
    out = []
    for rel, passage in allowed.items():
        p = repo / rel
        text = p.read_text() if p.is_file() else ""
        m = passage.search(text) if passage is not None else None
        part = (m.group() if m else "") if passage is not None else text
        if not EARLIER.search(part):
            out.append(rel)
    return out
