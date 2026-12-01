"""IESO's naming rules for the shared matcher (`chatlmp_markets.nodes.lexicon`).

Ontario's station codes are one word, cut to fit (invented examples: `QUILLVLE`, `MTNROCK`, `NCRESTLK`), often ending in
what kind of yard they are (`QUILLCTS`, `QUILLCGS`, `QUILLBESS`). A physical source spells the name out: `Quillville TS`,
`Mountain Rock Generating Station`, `Sir Foo Quill 2`. The rules here are general spellings of station names, written
from how such names are built. They are not a table of stations, and every example is invented.

- `DROP` are the words that say what a yard is, not which one;
- `SUFFIXES` are the same words as a code ends in them;
- `CODE_RULES` turn a code's short spellings into the long ones, as extra names of the code (`code_names`);
- `HONORIFICS` is a generic rule for a leading title or initials of a person's name on a plant, removed as a site-side
  alias (`site_aliases`); it names no plant.
"""
from __future__ import annotations

import re

from chatlmp_markets.nodes.lexicon import STATION_WORDS, Lexicon, code_key

# Longest first: the matcher's pattern tries them in order, and `HYDRO ONE` must win over `HYDRO`.
DROP = tuple(sorted({*STATION_WORDS, "HYDRO ONE", "ONTARIO POWER GENERATION", "TRANSFORMER STATION", "TRANSFORMER",
                     "TRANSMISSION STATION", "TRANSFER STATION", "GENERATING STATION", "GENERATION STATION",
                     "DISTRIBUTING STATION", "DISTRIBUTION STATION", "SWITCHING STATION", "COGENERATION", "WIND FARM",
                     "WIND POWER", "WIND PROJECT", "WIND ENERGY CENTRE", "WIND ENERGY", "ENERGY CENTRE", "ENERGY CENTER",
                     "POWER STATION", "SOLAR FARM", "SOLAR PROJECT", "SOLAR", "WIND",
                     "MTS", "CTS", "CGS", "CSS", "GS", "TS", "DS", "SS", "JCT", "INC", "LP", "LTD"},
                   key=len, reverse=True))
EXPAND = {"SAINT": "ST", "STE": "ST", "MT": "MOUNT", "MTN": "MOUNTAIN", "LK": "LAKE", "RD": "ROAD", "HWY": "HIGHWAY",
          "CTR": "CENTRE", "CENTER": "CENTRE", "RIV": "RIVER", "FLS": "FALLS"}
# `BESS` is left out on purpose: a battery usually borrows a neighbouring station's name without being that yard, so
# `QUILLBESS` must not stand for `QUILL` by name. Families still join them (`FAMILY_LEXICON`).
SUFFIXES = ("CTS", "CGS", "MTS", "WGS", "TS", "DS", "GS", "SS", "WF", "SF", "PGS")
CODE_RULES = ((r"VLE$", "VILLE"), (r"^MTN(?=[A-Z])", "MOUNTAIN"), (r"LK$", "LAKE"), (r"FLS$", "FALLS"),
              (r"^N(?=[A-Z]{5,}LAKE$)", "NORTH"), (r"^S(?=[A-Z]{5,}LAKE$)", "SOUTH"))
# A generic rule, not a list of names: a leading title and one name (`SIR FOO`), or one or two initials (`R H`, `D A`).
HONORIFICS = re.compile(r"^(SIR [A-Z]+|[A-Z](?: [A-Z])?)\s+(?=\S)")
_DROP_WORDS = re.compile(r"\b(" + "|".join(DROP) + r")\b")
TAIL_SOURCE = "osm-plant-tail"
_TAIL_STOP = frozenset({"NORTH", "SOUTH", "EAST", "WEST", "LAKE", "RIVER", "FALLS", "CREEK", "POWER", "ENERGY", "SOLAR",
                        "WIND", "PARK", "ROAD", "ISLAND", "BAY", "HILL", "HILLS", "CENTRE", "PROJECT", "FARM", "PLANT",
                        "STATION", "GENERATING", "FACILITY", "FACILITIES"})

LEXICON = Lexicon(owner="ieso", drop=DROP, expand=EXPAND, suffixes=SUFFIXES, min_stem=4, min_prefix=5, min_abbrev=5)
FAMILY_LEXICON = LEXICON.with_(suffixes=(*SUFFIXES, "BESS"))  # which codes are one family, not what a code is called


def code_names(code: str, lexicon: Lexicon = LEXICON) -> dict[str, str]:
    """A station code's names: the code, its stem without a yard suffix, a trailing unit number removed, and the
    long spellings `CODE_RULES` give. Normalised name → source."""
    out: dict[str, str] = {}
    for n in lexicon.code_names(code):
        out.setdefault(n, "code")
        bare = re.sub(r"\d+$", "", n)
        if bare != n and len(bare) >= 5:
            out.setdefault(bare, "code-stem")
    for n in list(out):
        for pattern, repl in CODE_RULES:
            long = re.sub(pattern, repl, n)
            if long != n:
                out.setdefault(long, "code-rule")
    return out


def site_aliases(name: str) -> list[str]:
    """Other spellings of a site's name: the name without a leading title or initials (`Sir Foo Quill 2` → `Quill 2`)."""
    up = re.sub(r"[.,]", " ", str(name).upper())
    up = re.sub(r"\s+", " ", up).strip()
    out = []
    bare = HONORIFICS.sub("", up)
    if bare != up:
        out.append(bare)
    return out


def plant_tails(name: str, lexicon: Lexicon = LEXICON) -> list[str]:
    """The last one or two words of a plant's name (`Ridge Canyon` → `CANYON`), once its station words are removed.
    A much weaker kind of name: kept under `TAIL_SOURCE`, which is not a primary source, so a tail alone can never earn
    a high grade. It helps a record find its plant, and a person reading the queue."""
    text = _DROP_WORDS.sub(" ", re.sub(r"\(.*?\)", " ", str(name).upper()))
    words = re.findall(r"[A-Z0-9]+", text)
    if len(words) < 2:
        return []
    out = []
    if len(words[-1]) >= 5 and words[-1] not in _TAIL_STOP:
        out.append(words[-1])
    if len(words) >= 3 and words[-2] not in _TAIL_STOP and len(words[-2]) + len(words[-1]) >= 7:
        out.append(f"{words[-2]} {words[-1]}")
    return out


def norm_name(name: str, lexicon: Lexicon = LEXICON) -> str:
    return lexicon.norm(name)


__all__ = ["DROP", "EXPAND", "SUFFIXES", "CODE_RULES", "LEXICON", "FAMILY_LEXICON", "TAIL_SOURCE", "code_names",
           "site_aliases", "plant_tails", "norm_name", "code_key"]
