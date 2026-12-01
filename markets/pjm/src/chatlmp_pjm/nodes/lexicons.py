"""How PJM-format files name stations, for the matcher (`chatlmp_markets.nodes.lexicon`). Every example below is
invented: no station code, name or abbreviation from PJM's files ships in this package.

PJM's bus model and contingency list name a station by its EMS name: at most 8 characters, cut mid-word (`ALDRTNVL`
for an invented "Alderton Valley"), often with something added that is not the station's name:

| Form | Invented examples | What it is |
|---|---|---|
| a company suffix | `QUILLBXY`, `ROOK XY` (with `XY` an owner suffix of the zone) | the owner, told apart from a same-named yard |
| a yard suffix | `MAPLESW`, `ORCHDTAP` | a switching station, a tap |
| a trailing digit | `WILLOWB4` | a voltage or a second yard |
| a leading number | `12 FERNA`, `07BRAMBL` | a station number |

A variant from these is a further name a code goes by, never a replacement: the code itself stays.

**Owner suffixes.** None ship: which suffixes a zone's codes carry is read from PJM's own files, so it is yours to
give (`set_zone_suffixes`, or `zone_suffixes` in the node build's inputs file). The generic yard suffixes
(`COMMON_SUFFIXES`) and the compass and street words (`EXPAND`) always apply.

**Long names.** The contingency list's `Name` field spells stations out: `L230.OakMeadow-Pinecrest.0001` is the line
between `OAKMEADW` and `PINECRST`, and `230/138.Larchmont.T2` a transformer at `LARCHMNT`. `contingency_names` reads
those, with a name attached to a code only when it fits that code, and they reach the matcher as filing names.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from chatlmp_markets.nodes.lexicon import STATION_WORDS, FilingNames, Lexicon, code_key

# Words on the site side (OSM names) that are no part of a station's identity: PJM's transmission owners.
OWNER_WORDS = ("AEP", "APS", "ATSI", "BGE", "COMED", "DOMINION", "DUKE", "FIRSTENERGY", "PECO", "PEPCO", "PPL", "PSEG",
               "PSE G", "UGI", "AMERICAN ELECTRIC POWER", "EKPC", "POTOMAC EDISON", "PENELEC", "METED", "JCPL", "TRANSMISSION")
EXPAND = {"JCT": "JUNCTION", "JUNC": "JUNCTION", "MT": "MOUNT", "HTS": "HEIGHTS", "N": "NORTH", "S": "SOUTH", "E": "EAST",
          "W": "WEST", "NE": "NORTHEAST", "NW": "NORTHWEST", "SE": "SOUTHEAST", "SW": "SOUTHWEST", "CR": "CREEK", "RD": "ROAD",
          "AVE": "AVENUE", "AV": "AVENUE", "PK": "PARK"}
# Suffixes a code may carry: a code also stands for its stem (`Lexicon.code_names`). "SW" here is a yard suffix on a
# whole code, a different thing from the compass word `S W`, which only `EXPAND` reads.
COMMON_SUFFIXES = ("SW", "TAP", "JCT")
# The owner suffixes each zone's codes carry, by zone: empty here, filled from your own reading of PJM's files
# (`set_zone_suffixes`; module docstring, "Owner suffixes").
ZONE_SUFFIXES: dict[str, tuple[str, ...]] = {}
MIN_VARIANT = 4  # a variant shorter than this says too little to be a name


def set_zone_suffixes(suffixes: Mapping[str, Iterable[str]]) -> None:
    """Use these owner suffixes per zone (zone -> suffixes, any case) from now on, in place of any given before."""
    ZONE_SUFFIXES.clear()
    ZONE_SUFFIXES.update({str(z).strip().upper(): tuple(str(s).strip().upper() for s in v if str(s).strip())
                          for z, v in suffixes.items()})


def lexicon(zone: str | None = None) -> Lexicon:
    """The lexicon for a transmission zone (`None`: the shared one, used on the site side and for filing names)."""
    return Lexicon(owner=zone or "default", drop=(*STATION_WORDS, *OWNER_WORDS), expand=EXPAND,
                   suffixes=(*COMMON_SUFFIXES, *ZONE_SUFFIXES.get(zone or "", ())))


SITE = lexicon()


def _spaced(code: str) -> str:
    return re.sub(r"[_\-]+", " ", code.upper()).strip()


def code_variants(code: str, zone: str | None = None) -> dict[str, str]:
    """Every normalised name a code goes by, each → how it was derived. The first is the code's own key."""
    lex = lexicon(zone)
    out: dict[str, str] = {}

    def add(name: str, how: str) -> None:
        if name and (len(name) >= MIN_VARIANT or not out):
            out.setdefault(name, how)

    key = code_key(code)
    add(key, "code")
    for stem in lex.code_names(code)[1:]:
        add(stem, "code-suffix")
    expanded = lex.norm(_spaced(code))
    add(expanded, "code-expanded")
    m = re.match(r"^\s*(?:[A-Z]?\d+)\s*(.+)$", code.upper())
    if m and re.search(r"[A-Z]{3}", m.group(1)):
        rest = m.group(1)
        add(code_key(rest), "code-number")
        add(lex.norm(_spaced(rest)), "code-number")
    d = re.sub(r"\d+$", "", key)
    if d != key and len(d) >= MIN_VARIANT:
        add(d, "code-digit")
    for name in list(out):  # a suffix under a trailing digit or a number: 12 FERNA XY
        for suf in lex.suffixes:
            if name.endswith(suf) and len(name) - len(suf) >= MIN_VARIANT:
                add(name[: -len(suf)], "code-suffix")
    return out


# ---- the contingency list's names ----------------------------------------------------------------------------------
_LINE = re.compile(r"^L\d+(?:\.\d+)?\.(.+)$")
_XF = re.compile(r"^\d+(?:\.\d+)?/\d+(?:\.\d+)?\.([^.]+)")
_DTX = re.compile(r"^DTX\d+(?:\.\d+)?\.([^.]+)")
_UNIT = re.compile(r"^([A-Za-z][A-Za-z ]+)\.(?:CT|ST|GT|U|UNIT|GEN)\s*\d", re.I)


def words(name: str) -> str:
    """`OakMeadow` → `Oak Meadow`, `52ndAve` → `52nd Ave` (invented), with any trailing note in brackets removed."""
    s = re.sub(r"[(\[{<].*$", " ", name)
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", s)
    s = re.sub(r"(?<=[A-Z])(?=[A-Z][a-z])", " ", s)
    return " ".join(s.split()).strip(" .")


def line_ends(name: str) -> tuple[str, ...]:
    """The station names a line contingency's `Name` gives, in order (`L138.A-B.1` → (A, B)); () when it has no such."""
    m = _LINE.match(name.strip())
    if not m:
        return ()
    body = re.split(r"\s*\+\s*", m.group(1))[0]  # "...-Pinecrest.2 + U5 + U6": the line comes first
    return tuple(w for w in (words(p) for p in body.split(".")[0].split("-")) if w)


def station_name(name: str) -> str | None:
    """The one station a transformer, tower or unit contingency names (`230/138.Larchmont.T2`), or None."""
    for rx in (_XF, _DTX, _UNIT):
        m = rx.match(name.strip())
        if m:
            w = words(m.group(1))
            return w or None
    return None


def fits(code: str, zone: str | None, name: str) -> int:
    """How well a long name fits a code: the name tier (3 exact, 2 prefix, 1 abbreviation) of its best variant."""
    n = SITE.norm(name)
    if not n:
        return 0
    return max(max(SITE.tier(v, n), SITE.tier(n, v)) for v in code_variants(code, zone))


@dataclass(frozen=True)
class NamedRecord:
    """A contingency whose `Name` could give long names: its id, its stations, and the names it spells out."""

    record: str
    stations: tuple[str, ...]
    names: tuple[str, ...]


def _order(x: int, y: int) -> tuple[int, int, int]:
    """How to rank a name order on a two-ended line: an exact fit first (`HAZELBY`/"Hazelby" and `HAZELBYR`/"Hazelby Road"
    must not cross just because each is a prefix of the other's name), then the weaker fit, then the sum."""
    return ((x == 3) + (y == 3), min(x, y), x + y)


def filings(records: Iterable[NamedRecord], zones: Mapping[str, str | None]) -> tuple[list[FilingNames], dict]:
    """`FilingNames` for `code_side_names` from a contingency list. A name goes to a code only if it fits it, and a
    two-ended line's two names only in the order that fits; a record that fits neither way gives nothing. A single name
    goes to the single station that fits."""
    out, stats = [], {"read": 0, "two_ended": 0, "single": 0, "unfit": 0}
    for r in records:
        stats["read"] += 1
        if len(r.names) == 2 and len(r.stations) == 2:
            a, b = r.stations
            direct = _order(fits(a, zones.get(a), r.names[0]), fits(b, zones.get(b), r.names[1]))
            crossed = _order(fits(a, zones.get(a), r.names[1]), fits(b, zones.get(b), r.names[0]))
            if direct[1] and direct >= crossed:
                out.append(FilingNames(r.record, a, b, r.names[0], r.names[1]))
                stats["two_ended"] += 1
            elif crossed[1]:
                out.append(FilingNames(r.record, a, b, r.names[1], r.names[0]))
                stats["two_ended"] += 1
            else:
                stats["unfit"] += 1
        elif len(r.names) == 1:
            fit = [s for s in r.stations if fits(s, zones.get(s), r.names[0])]
            if len(fit) == 1:
                out.append(FilingNames(r.record, fit[0], "", r.names[0], ""))
                stats["single"] += 1
            else:
                stats["unfit"] += 1
    return out, stats


__all__ = ["OWNER_WORDS", "EXPAND", "ZONE_SUFFIXES", "COMMON_SUFFIXES", "SITE", "NamedRecord", "lexicon", "code_variants",
           "words", "line_ends", "station_name", "fits", "filings", "set_zone_suffixes"]
