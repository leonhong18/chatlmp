"""Every image referenced from Markdown exists, and every screenshot on disk is referenced
(the screenshot diet: keep only what README.md and docs/ actually show)."""
import re
from pathlib import Path

COMPONENT = "docs"  # tests/components.py
ROOT = Path(__file__).resolve().parents[1]
IMG = re.compile(r'!\[[^\]]*\]\(([^)\s]+)(?:\s+"[^"]*")?\)')


def _markdown_files():
    return [ROOT / "README.md"] + sorted((ROOT / "docs").rglob("*.md"))


def _referenced_images():
    refs = {}
    for f in _markdown_files():
        for m in IMG.finditer(f.read_text()):
            target = m.group(1)
            if target.startswith("http"):
                continue
            if not re.search(r"\.(png|jpg|jpeg|gif|webp)$", target, re.I):
                continue
            refs.setdefault((f.parent / target).resolve(), []).append(f)
    return refs


def test_every_referenced_image_exists():
    refs = _referenced_images()
    missing = [(str(p.relative_to(ROOT)), [str(f.relative_to(ROOT)) for f in srcs])
               for p, srcs in refs.items() if not p.is_file()]
    assert not missing, "broken image link(s): " + "; ".join(f"{p} referenced from {srcs}" for p, srcs in missing)


def test_no_unreferenced_screenshots():
    referenced = {p.resolve() for p in _referenced_images()}
    shots = ROOT / "docs" / "screenshots"
    orphans = sorted(
        str(p.relative_to(ROOT)) for p in shots.iterdir()
        if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".gif", ".webp") and p.resolve() not in referenced
    )
    assert not orphans, "unreferenced screenshot(s), remove or reference them: " + ", ".join(orphans)
