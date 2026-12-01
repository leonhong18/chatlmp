"""The frozen surface: every exported name of the frozen modules, every field of their records and every allowed
value of their `Literal` fields, as `frozen_surface.json` pins them. A change here changes what later packages build
against: make it on purpose, by the rules of docs/interfaces.md "Changing a frozen interface", and update the JSON in
the same commit.

The JSON's `v1` section is interface version 1 as it was frozen, less the pins of a separately installed package that
this one never imports; `tests/test_interface_v2.py` checks that the current surface only adds to it (names, trailing
fields with defaults, literal values) except for the removals recorded there, so every other v1 caller still works."""
from __future__ import annotations

import dataclasses
import importlib
import json
from pathlib import Path

import chatlmp_markets
from chatlmp_markets.model._frozen import _hints, _literal_values

RAW = json.loads((Path(__file__).with_name("frozen_surface.json")).read_text())
HOW = "a frozen interface changed: follow docs/interfaces.md \"Changing a frozen interface\" and update " \
      "tests/frozen_surface.json"


def _importable(m: str) -> bool:
    try:
        importlib.import_module(m)
    except ImportError:
        return False
    return True


ABSENT = frozenset(m for m in RAW["exports"] if not _importable(m))


def _owner(key: str) -> str:
    """The pinned module a `fields` or `literals` key belongs to: the longest one it starts with."""
    return max((m for m in RAW["exports"] if key == m or key.startswith(m + ".")), key=len, default=key)


def _here(section: dict) -> dict:
    return {k: v for k, v in section.items() if _owner(k) not in ABSENT}


PINNED = {**RAW, "exports": _here(RAW["exports"]), "fields": _here(RAW["fields"]), "literals": _here(RAW["literals"]),
          "v1": {k: _here(v) for k, v in RAW["v1"].items()}}


def test_every_pinned_module_imports():
    """Every module the JSON pins is part of this package: a pin of anything else is left out of the JSON, not skipped."""
    assert ABSENT == frozenset(), sorted(ABSENT)


def _names(m: str) -> list[str]:
    mod = importlib.import_module(m)
    return getattr(mod, "__all__", None) or [n for n in PINNED["exports"][m] if hasattr(mod, n)]


def surface() -> dict:
    out = {"exports": {}, "fields": {}, "interface_version": chatlmp_markets.INTERFACE_VERSION}
    for m in PINNED["exports"]:
        mod = importlib.import_module(m)
        names = _names(m)
        out["exports"][m] = sorted(names)
        for n in names:
            o = getattr(mod, n)
            if isinstance(o, type) and dataclasses.is_dataclass(o):
                out["fields"][f"{m}.{n}"] = [f.name for f in dataclasses.fields(o)]
    return out


def literals() -> dict[str, list]:
    """{"module.Record.field": [allowed values]} for every `Literal` field of an exported record."""
    out: dict[str, list] = {}
    for m in PINNED["exports"]:
        mod = importlib.import_module(m)
        for n in _names(m):
            o = getattr(mod, n)
            if not (isinstance(o, type) and dataclasses.is_dataclass(o)):
                continue
            try:
                hints = _hints(o)
            except Exception:  # a record whose annotations do not resolve here pins no literals
                continue
            for f in dataclasses.fields(o):
                allowed = _literal_values(hints.get(f.name))
                if allowed is not None:
                    out[f"{m}.{n}.{f.name}"] = sorted(map(repr, allowed))
    return out


def test_the_frozen_surface_is_unchanged():
    now = surface()
    assert now["interface_version"] == PINNED["interface_version"], HOW
    assert now["exports"] == PINNED["exports"], HOW
    assert now["fields"] == PINNED["fields"], HOW


def test_the_literal_values_are_unchanged():
    assert literals() == PINNED["literals"], HOW
