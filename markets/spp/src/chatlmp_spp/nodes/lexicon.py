"""SPP's naming rules for matching EMS station codes to physical sites.

These are written by hand from the shapes the codes and the site names take, and they hold no market data: every code
and site name below is an invented example.

- **`SITES`** normalises the physical side. OpenStreetMap names carry a station word (`Substation`, `Switching Station`,
  `Interchange`) and sometimes the operator (`AEP SWEPCO Example Road Substation`); neither names the place.
- **`LEXICONS`** normalises the code side, per EMS area. Words a code separates with `_` are expanded (`W_YALE` is
  `WEST YALE`).
- **`code_names`** gives every name a station code stands for: the code, its expansion, its stem without a trailing unit
  digit (`KELP3` is station `KELP`, number 3) unless the area has a station by that stem's code, and OPPD's `SUB4471`
  as the `S4471` a map writes.

An abbreviation with its vowels dropped (`BRKFLD` for Brookfield) is left to the shared abbreviation tier on purpose.
That tier cannot grade high, so such a station goes to the curation queue. Writing a decoder that promotes it would
quietly lower the auto-accept rule.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

from chatlmp_markets.nodes.lexicon import STATION_WORDS, Lexicon, Lexicons, code_key

_SITE_WORDS = ("SWITCHING STATION", "SWITCH STATION", "INTERCHANGE", "SUBSTATION", "TERMINAL", "SWITCHRACK", "RACK",
               "TRANSITION", "CONVERTER", "ENERGY CENTER", "GENERATING STATION", "POWER STATION", "POWER PLANT",
               "COGENERATION STATION", "WIND FARM", "SOLAR FARM")
_OPERATORS = ("AEP", "SWEPCO", "PSO", "OG&E", "OGE", "OPPD", "NPPD", "LES", "GRDA", "KCPL", "EVERGY", "WESTAR", "XCEL",
              "SPS", "WFEC", "WAPA", "ITC", "SUNFLOWER", "MIDWEST ENERGY", "EMPIRE", "LIBERTY", "BPU", "IP&L")
COMPASS = {"N": "NORTH", "S": "SOUTH", "E": "EAST", "W": "WEST", "NE": "NORTHEAST", "NW": "NORTHWEST", "SE": "SOUTHEAST",
           "SW": "SOUTHWEST"}
WORDS = {**COMPASS, "JCT": "JUNCTION", "JUNC": "JUNCTION", "CTY": "COUNTY", "MTN": "MOUNTAIN", "FT": "FORT",
         "CK": "CREEK", "CRK": "CREEK", "RD": "ROAD", "HWY": "HIGHWAY", "LK": "LAKE", "PT": "POINT", "ST": "STREET"}

SITES = Lexicon(owner="osm", drop=tuple(dict.fromkeys((*_SITE_WORDS, *STATION_WORDS, *_OPERATORS))))
_CODES = Lexicon(owner="spp", expand=WORDS, drop=("TAP",))
LEXICONS = Lexicons(default=_CODES, owners={"OPPD": _CODES.with_(owner="OPPD")})

_UNIT_DIGIT = re.compile(r"^(.*?[A-Z])\d{1,2}$")
_NUMBERED = re.compile(r"^SUB(\d{3,4})$")
_MIN_STEM = 4


def code_names(station: str, area: str | None = None, others: Iterable[str] = ()) -> dict[str, str]:
    """Normalised name → source, for one EMS station code. `others`: the other station codes of its area. An EMS code is
    unique within its area, so a stem that is itself one of them (`MAPLETN2` beside `MAPLETN`) names that other station,
    not a unit of this one, and is left out."""
    lex = LEXICONS.for_owner(area)
    key = code_key(station)
    names = {key: "code"}
    expanded = lex.norm(station)
    if expanded:
        names.setdefault(expanded, "code")
    stem = _UNIT_DIGIT.match(key)
    if stem and len(stem.group(1)) >= _MIN_STEM and stem.group(1) not in {code_key(o) for o in others}:
        names.setdefault(stem.group(1), "code")
    numbered = _NUMBERED.match(key)
    if numbered and area in ("OPPD", "NPPD"):
        names.setdefault(f"S{numbered.group(1)}", "code")
    return names
