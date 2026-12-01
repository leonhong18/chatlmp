"""`python -m chatlmp_ieso.guide` prints the market guide, so an agent outside this repository can read it. The wheel
ships it inside the package at `docs/guide/ieso.md`, where `markets guide --market ieso` also finds it; a source checkout
has it at the repository's root."""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def path() -> Path:
    bundled = HERE / "docs" / "guide" / "ieso.md"
    return bundled if bundled.is_file() else HERE.parents[1] / "docs" / "guide" / "ieso.md"


def text() -> str:
    return path().read_text(encoding="utf-8")


if __name__ == "__main__":
    sys.stdout.write(text())
