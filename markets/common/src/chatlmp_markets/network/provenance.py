"""What a build read, for its report and the release packer: each public input's file name and year, and which of the
tables that shape a released case came from somewhere other than this package.

`inputs(...)` gives `{key: {"file": <file name>, "vintage": <year or None>}}`: the file's name only (never its folder),
and the year in that name (EIA and the Census Bureau put the data year in their file names: `eia8602025.zip`,
`2024_Gaz_counties_national.zip`). The packer copies the years into the asset's source list, so the credit names the
vintage EIA asks for.

`replaced` lists the asset-shaping tables a user supplied instead of the packaged ones (an operator table that differs
from `regions/operator_rules.csv`, footprints read from a file rather than drawn from EIA-861 and the Census
gazetteer, extra converter stations). Such a build is a local one: the packer refuses it, as it refuses an enriched
one, because the packer cannot tell where a user's table came from.
"""
from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping
from pathlib import Path

from ..release.layout import vintage  # the one rule, shared with the packer (standard library only)


def describe(value) -> dict | None:
    """`{"file", "vintage"}` for one input (a path, or a list of paths: their names and years joined), None when unset."""
    if value is None or value == "" or value == []:
        return None
    items = list(value) if isinstance(value, (list, tuple)) else [value]
    names = [Path(str(v)).name for v in items]
    years = sorted({y for y in (vintage(n) for n in names) if y})
    return {"file": ", ".join(names), "vintage": ", ".join(years) or None}


def inputs(values: Mapping[str, object], keys: Iterable[str]) -> dict[str, dict]:
    """`describe` for each of `keys` that `values` sets."""
    out = {}
    for k in keys:
        d = describe(values.get(k))
        if d is not None:
            out[k] = d
    return out


def sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def same_file(a: str | Path, b: str | Path) -> bool:
    """True when the two files hold the same bytes."""
    try:
        return sha256(a) == sha256(b)
    except OSError:
        return False


__all__ = ["describe", "inputs", "same_file", "sha256", "vintage"]
