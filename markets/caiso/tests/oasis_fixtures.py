"""Build OASIS downloads from the synthetic fixture folders (`tests/fixtures/oasis/<zip stem>/<members>`): raw zips
are git-ignored, so each test zips the folder it needs into its own temporary directory."""
from __future__ import annotations

import zipfile
from pathlib import Path

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "oasis"


def folders() -> list[Path]:
    return sorted(p for p in FIXTURES.iterdir() if p.is_dir())


def find(fragment: str) -> Path:
    hits = [p for p in folders() if fragment in p.name]
    if len(hits) != 1:
        raise LookupError(f"{fragment!r} matches {[p.name for p in hits]}")
    return hits[0]


def build(folder: Path | str, where: Path, *, name: str | None = None, transform=None) -> Path:
    """Zip a fixture folder as OASIS would serve it (`<stem>.zip`). `transform(member name, text) -> text` edits a
    member on the way (fuzzing)."""
    src = find(folder) if isinstance(folder, str) else folder
    out = where / (name or f"{src.name}.zip")
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for m in sorted(src.iterdir()):
            text = m.read_text(encoding="utf-8")
            if transform is not None:
                text = transform(m.name, text)
            z.writestr(m.name, text)
    return out
