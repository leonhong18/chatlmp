"""Which market location a PJM pricing point is, from the name and type PJM's own files give it.

The package names no hub, zone or interface point and holds no pricing-point id: all of them are read from the files a
person saved (the hub, aggregate and interface definitions, a price file's own rows). `location_of` turns a point's
name and PJM type into a location id: a hub by its name without the word HUB, upper case, words joined by `_`
(an invented `ALPHA-BRAVO HUB` is `hub.ALPHA_BRAVO`), an interface point the same way (`interface.<name>`), a zone by its name as
written (`zone.<name>`). Any other type (a bus, an aggregate) is no named location.
"""
from __future__ import annotations

import re

KINDS = {"HUB": "hub", "INTERFACE": "interface", "ZONE": "zone"}


def slug(name: str) -> str:
    """A pricing point's name as a location id's tail: upper case, without a final HUB, words joined by `_`."""
    s = re.sub(r"\bHUB\s*$", "", str(name or "").strip().upper())
    return re.sub(r"[^A-Z0-9]+", "_", s).strip("_")


def location_of(name: str, kind: str) -> str | None:
    """The location (`hub.<name>`, `zone.<name>`, `interface.<name>`) a pricing point of this name and PJM type (HUB,
    ZONE, INTERFACE; any case) is, or None for any other type or a blank name."""
    k = KINDS.get(str(kind or "").strip().upper())
    if k is None:
        return None
    tail = str(name or "").strip() if k == "zone" else slug(name)
    return f"{k}.{tail}" if tail else None


__all__ = ["KINDS", "location_of", "slug"]
