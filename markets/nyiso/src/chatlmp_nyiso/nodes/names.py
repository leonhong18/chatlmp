"""NYISO's pricing-point names: what a name says about the resource behind it, and the station it sits at.

The generator list (P-19) and the transmission-node list (P-66) name points in two styles:

- generators: `STATION___UNIT` (`CORLINE___1`), or a unit designator straight after the station (`VASTORIA_GT4_3`,
  `MARRETT_IC_10`, `ZETHPAGE_CC_5`), sometimes behind an owner's prefix (`NYPA_VARNON_____GT2`, `PPL TILGRIM_ST_GT1`);
- transmission nodes: `STATION_kV_element`, the station an eight-character code padded with underscores
  (`GRADY____115KV_TB2`, `VOMER_HL_115KV_TB2`), the voltage written `115KV` or `69_KV`.

(Every name in these examples is invented, in the shape NYISO's lists use.)

`classify` sorts a point into what it is, because a large part of the generator list is not a physical bus:

| Class | What it is | Why it has no bus of its own |
|---|---|---|
| `physical` | a generator or storage resource at a bus inside the New York control area | it has one |
| `node` | a transmission node (P-66) | it has one |
| `reference` | the LBMP reference point, at the Marcy 345 kV substation (MST 2.18) | it has one, named by the tariff |
| `external` | a unit in a neighbouring market, or a proxy bus | it is outside the rebuilt New York network |
| `virtual` | a zone's virtual-trading point (`*_GEN_HUB`), a scheduling construct (`AMO_*`, `*_TRANS_STRIKE`) | none exists |
| `aggregate` | a demand-response, DER or SP-parent aggregation (`*_DRP`, `*_DER*`, `*_DSASP`, `PARENT_SP_*`) | many sites, one price point |

`station_names` gives the name(s) a physical point's station could go by. Every rule reads only the published name.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# NYISO's own zone and reference-row names (params: aggregates.*.name), used only to read the user's own files.
NYCA_ZONES = frozenset({"WEST", "GENESE", "CENTRL", "NORTH", "MHK VL", "CAPITL", "HUD VL", "MILLWD", "DUNWOD", "N.Y.C.",
                        "LONGIL"})
EXTERNAL_ZONES = frozenset({"H Q", "NPX", "O H", "PJM"})
CLASSES = ("physical", "node", "reference", "external", "virtual", "aggregate")

_AGGREGATE = re.compile(r"(_DRP$|_DRP_|DSASP|^PARENT_SP_|_DER\d*$|_DER_|_D_[A-Z0-9_]*DER|_AGG\d*$|_VPP\b)")
_VIRTUAL = re.compile(r"(_GEN_HUB$|^AMO_|TRANS_STRIKE)")
_REFERENCE = "NYISO_LBMP_REFERENCE"  # NYISO's own name for the reference row, used only to read the user's own files
# A unit designator: what follows the station in a generator name (kept as written; the first such token ends the
# station). Digits alone, a lettered unit (GT4, IC, CC2, ST1, U3) or a resource word.
_UNIT = re.compile(r"^(?:\d+[A-Z]?|[A-Z]?\d+|GT\d*|IC\d*|CC\d*|ST\d*|CT\d*|CTG\d*|GS\d*|CHP\d*|U\d+|G\d+|PS\d*|UNIT\d*|HY|HYD|"
                   r"HYDRO|LFGE?|LFG|WT|WIND|PWR|POWER|SOLAR|PV|BESS|ESR|STORAGE|NUG|COGEN|COGENERATION|DIESEL|RES|REC|LBMP|"
                   r"REV|BTM|OCC|I|II|III|IV)$")
# Owner prefixes a generator-list name can begin with (`NYPA_VARNON_____GT2`, invented station): company and utility
# abbreviations seen at the start of names on NYISO's generator list. Kept because the matcher must strip them to read
# the station out of a name in the user's own list; they name owners, never a resource, PTID or value.
_OWNER = ("NYPA", "NM", "NEG", "PPL", "NYS", "IP", "CH", "CE", "LI", "NYSEG", "RGE", "RG&E", "AES", "KCE", "SITHE",
          "EXELON", "ENTERGY", "CALPINE", "FPL", "KEDC", "KIAC")
# Words that name nothing on their own: a station is never known by one of these alone.
_GENERIC = frozenset({"GENERAL", "LOWER", "UPPER", "HIGH", "LITTLE", "SOUTH", "NORTH", "EAST", "WEST", "CENTRAL", "RED",
                      "MODEL", "NINE", "NEW", "OLD", "GREAT", "BIG", "GRAND", "NEG", "NM", "HYDRO", "POWER", "ENERGY",
                      "SOLAR", "WIND", "RIVER", "LAKE", "FALLS", "POINT"})
_KV = re.compile(r"^(?P<station>.+?)_+(?P<kv>\d+)_?KV(?:_+(?P<element>.*))?$", re.I)
# A generator-style point that spells its voltage out (a Reverse-LBMP point, `W7TH_ST_138_KV_99X11_REV_LBMP_J`, invented)
_GEN_KV = re.compile(r"^(?P<station>[A-Z0-9_. ]+?)_(?P<kv>\d{2,3})_KV_", re.I)
_DIRECTION = {"N": "NORTH", "S": "SOUTH", "E": "EAST", "W": "WEST"}


@dataclass(frozen=True, slots=True)
class Parsed:
    """A point's name read apart: `cls` (module docstring), `stations` the candidate station names (best first, all
    NYISO's spelling), `kv` the voltage the name states (kV) and `element` the rest of a transmission-node name."""

    name: str
    cls: str
    stations: tuple[str, ...]
    kv: float | None = None
    element: str | None = None


def is_external(zone: str) -> bool:
    return zone.strip() in EXTERNAL_ZONES


def classify(name: str, zone: str) -> str:
    """The class of a P-19 row: its zone and its name (module docstring)."""
    n = name.strip().upper()
    if n == _REFERENCE:
        return "reference"
    if is_external(zone):
        return "external"
    if _VIRTUAL.search(n):
        return "virtual"
    if _AGGREGATE.search(n):
        return "aggregate"
    return "physical"


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s.replace("_", " ")).strip()


def _strip_owner(s: str) -> str | None:
    """A station name without an owner's leading word, when one is there and something is left."""
    words = s.split(" ")
    if len(words) >= 2 and words[0] in _OWNER:
        return " ".join(words[1:])
    return None


def _stations_of_generator(name: str) -> tuple[str, ...]:
    """Station names of a generator-list name, best first: the part before `___`, else the leading tokens before the
    first unit designator; then that without an owner's prefix, and the first word when the name is two or more words
    (a generator can be named after only part of its station)."""
    n = name.strip().upper()
    if _REFERENCE == n:
        return ("MARCY",)
    m = _GEN_KV.match(n)
    tail = ""
    if "___" in n:
        head, tail = n.split("___", 1)
    elif m:
        head = m.group("station")
    else:
        kept: list[str] = []
        for tok in re.split(r"_+", n):
            if kept and _UNIT.match(tok):
                break
            kept.append(tok)
        head = "_".join(kept)
    base = _clean(head)
    out = []
    words = [t for t in _clean(tail).split(" ") if t]
    if words and not all(_UNIT.match(t) for t in words):  # the part after `___` reads as a name, not a unit
        out.append(f"{base} {' '.join(t for t in words if not _UNIT.match(t))}".strip())
    out.append(base)
    bare = _strip_owner(base)
    if bare:
        out.append(bare)
    for b in tuple(out):
        first = b.split(" ")[0]
        if " " in b and len(first) >= 4 and first not in _DIRECTION:
            out.append(first)
    return tuple(dict.fromkeys(x for x in out if x and x not in _GENERIC))


def parse_generator(name: str, zone: str) -> Parsed:
    """A P-19 name read apart. A Reverse-LBMP-style point keeps its stated voltage; the reference point is the Marcy
    345 kV substation (MST 2.18)."""
    if name.strip().upper() == _REFERENCE:
        return Parsed(name, "reference", ("MARCY",), 345.0)
    m = _GEN_KV.match(name.strip().upper())
    return Parsed(name, classify(name, zone), _stations_of_generator(name), float(m.group("kv")) if m else None)


def parse_node(name: str) -> Parsed:
    """A P-66 `STATION_kV_element` name read apart. A name that does not parse keeps itself as the station (a list
    change shows up as an empty voltage, never as an error)."""
    m = _KV.match(name.strip())
    if not m:
        return Parsed(name, "node", (_clean(name).upper(),))
    return Parsed(name, "node", (_clean(m.group("station")).upper(),), float(m.group("kv")),
                  _clean(m.group("element") or "") or None)


def direction_forms(code: str) -> tuple[str, ...]:
    """A code's readings with a leading direction letter written out: `EVARNOCK` → EAST VARNOCK, `N.PELSTON` → NORTH
    PELSTON (invented). Only proposals: they are compared with site names like any other name."""
    c = code.strip().upper()
    m = re.match(r"^([NSEW])\.?\s*(.+)$", c)
    return (f"{_DIRECTION[m.group(1)]} {m.group(2)}",) if m and len(m.group(2)) >= 3 else ()


__all__ = ["CLASSES", "EXTERNAL_ZONES", "NYCA_ZONES", "Parsed", "classify", "direction_forms", "is_external",
           "parse_generator", "parse_node"]
