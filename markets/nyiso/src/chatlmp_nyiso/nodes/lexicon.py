"""NYISO's naming lexicon: how a station name is brought to one form on both sides, and how its 8-character codes
compare with full names.

NYISO's transmission-node codes are truncated station names (invented examples: `PRASTLHL` for Prastol Hill,
`MDSNBRDG` for Mudson Bridge, `ZUENSBRY` for Zueensbury): vowels and doubled letters left out, the end sometimes cut. The shared name tiers
grade these `abbrev` (`name_tier`, tier 1), which never reaches a high grade. `NyisoLexicon.tier` adds one rule: a
code that is the site name's letters with only vowels and doubled letters removed (`skeleton`), up to a short tail, is
tier 2. The rule is deliberately tight, and the blind holdout measures it.
"""
from __future__ import annotations

import re

from chatlmp_markets.nodes.lexicon import STATION_WORDS, Lexicon, name_tier

from . import names

VOWELS = frozenset("AEIOU")
MIN_SKELETON = 5  # a shorter code is too likely to fit by chance
MAX_TAIL = 3  # letters of the site name a code may stop short of
MAX_STRETCH = 2.0  # the site name at most this many times as long as the code


def skeleton(code: str, site: str) -> bool:
    """`code` is the first letters of `site` with only vowels and doubled letters left out, and at most MAX_TAIL
    letters of `site` left over at the end (`PRASTLHL` / `PRASTOLHILL`, `FRDGHMPT` / `FRIDGEHAMPTON`; invented)."""
    if len(code) < MIN_SKELETON or len(site) > MAX_STRETCH * len(code) or not code or code[0] != site[0]:
        return False
    i = 0
    for k, ch in enumerate(site):
        if i < len(code) and ch == code[i]:
            i += 1
            continue
        if i == len(code):
            return len(site) - k <= MAX_TAIL
        if ch not in VOWELS and not (k and site[k - 1] == ch):
            return False
    return i == len(code)


# Words that say what a site is, not which site it is, added to the shared ones.
PLANT_WORDS = ("GENERATING STATION", "GENERATING", "GENERATOR", "GENERATION", "POWER STATION", "POWER PROJECT",
               "PROJECT", "COGENERATION", "FACILITY", "CENTER", "CENTRE", "UNIT", "LLC", "INC")


class NyisoLexicon(Lexicon):
    """The shared lexicon, with the `skeleton` tier for 8-character codes (module docstring)."""

    def tier(self, c: str, n: str) -> int:
        t = name_tier(c, n, self.min_prefix, self.min_abbrev)
        return 2 if t < 2 and skeleton(c, n) else t


LEXICON = NyisoLexicon(owner="nyiso", drop=(*PLANT_WORDS, *STATION_WORDS),
                       expand={"ST": "STREET", "AVE": "AVENUE", "RD": "ROAD", "MT": "MOUNT", "FT": "FORT"})


def code_names(point: names.Parsed, source: str = "code") -> dict[str, str]:
    """Normalised name → source for a point's published name: its candidate stations and, for a code, the reading with
    a leading direction letter written out."""
    out: dict[str, str] = {}
    for s in point.stations:
        m = re.fullmatch(r"STA\s*(\d+)", s)  # numbered stations (`STA_99`) go by "Station 99" on the map
        if m:
            out.setdefault(m.group(1), f"{source} numbered")
            continue
        n = LEXICON.norm(s)
        if n and not n.isdigit():
            out.setdefault(n, source)
        for form in names.direction_forms(s):
            d = LEXICON.norm(form)
            if d and not d.isdigit():
                out.setdefault(d, f"{source} direction")
    return out


__all__ = ["LEXICON", "NyisoLexicon", "PLANT_WORDS", "code_names", "skeleton"]
