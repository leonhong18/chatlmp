"""The core's lock stays above the releases with public advisories (OSV): Pillow before 13.0.0 and certifi before
2026.10.18 (the emSign roots). A re-lock that moved either back fails here."""
import re
import tomllib
from pathlib import Path

COMPONENT = "product"  # tests/components.py
LOCK = Path(__file__).resolve().parents[1] / "uv.lock"
FLOORS = {"pillow": (13, 0, 0), "certifi": (2026, 10, 18)}


def _version(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def test_the_lock_is_above_the_advisories():
    pkgs = {p["name"]: p["version"] for p in tomllib.loads(LOCK.read_text())["package"]}
    for name, floor in FLOORS.items():
        assert name in pkgs, name
        assert _version(pkgs[name]) >= floor, (name, pkgs[name])
