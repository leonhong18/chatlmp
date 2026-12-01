"""Name and abbreviation lexicons: how one owner's station names normalise and compare.

A market names its pricing nodes after stations, in its own short forms: ERCOT's short settlement-point codes, PJM's
8-character bus-model names, SPP's EMS station abbreviations, CAISO's FNM names. A physical source (OpenStreetMap,
a filing) spells the same station in full. Every code and name in this module's examples is invented (a code `ZEPQY`
for a station `Zephyr Quarry`). A `Lexicon` holds one owner's rules for bringing both sides to one form:

- **`drop`**, the station words that carry no identity (`SUBSTATION`, `SWITCHYARD`, `POI`), removed before a compare;
- **`expand`**, abbreviations written out (`JCT` → `JUNCTION`, `MTN` → `MOUNTAIN`), applied word by word;
- **`suffixes`**, code endings that name a yard type, not the station (ERCOT's `SW`, `SS`, `C`): a code also
  stands for its stem;
- **`stem`**, a pattern that takes the station part out of a bus name (a PSS/E name `ZEPHQRY_8` → `ZEPHQRY`).

`name_tier` grades a code-side string against a site-side name: 3 exact, 2 prefix, 1 abbreviation, 0 none: one tier
rule, shared by every market. `code_side_names` builds every name a
code is known by, and reads a filing's names the other way round when they are swapped, or drops one that is
another code's own name.

A `Lexicons` set picks the lexicon by owner (a transmission-owner prefix such as `MEC` or `EES` in a constraint
string), falling back to its default.
"""
from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

# The station words dropped before a compare: plain English, shared by every owner.
STATION_WORDS = ("SUBSTATION", "SUBSTA", "SUBST", "SUB", "SWITCHING", "SWITCHYARD", "SWITCH", "SWYD", "STATION", "SS",
                 "YARD", "POWER PLANT", "PLANT", "INTERCONNECTION", "INTERCONNECT", "POI")
MIN_ABBREV, MIN_PREFIX = 4, 5
MIN_OTHER = 6  # a filing name this long that is exactly another code's own name is that station's
TIER_NAMES = {3: "exact", 2: "prefix", 1: "abbrev"}
_KV = r"\d+\s*(/\s*\d+\s*)?KV(?![A-Z])"  # a kV tag ends the word: `9 KVITEK` keeps its name


def fold(text: object) -> str:
    """Accents off (`Peña` → `Pena`, `Québec` → `Quebec`): the letters a name keeps when only A-Z are compared."""
    return "".join(c for c in unicodedata.normalize("NFKD", str(text)) if not unicodedata.combining(c))


def code_key(code: object) -> str:
    """Accents folded, upper case, letters and digits only: `ZEP QY-1` → `ZEPQY1`, `PEÑA` → `PENA`."""
    return re.sub(r"[^A-Z0-9]", "", fold(code).upper())


def is_subseq(short: str, long: str) -> bool:
    """Every character of `short`, in order, somewhere in `long`."""
    it = iter(long)
    return all(ch in it for ch in short)


def name_tier(c: str, n: str, min_prefix: int = MIN_PREFIX, min_abbrev: int = MIN_ABBREV) -> int:
    """How well a code-side string `c` names a site-side name `n` (both normalised): 3 exact, 2 prefix, 1
    abbreviation (same first two letters, `c` a subsequence of `n`, `n` at most three times as long), 0 none. A
    longer code-side name (VELMORNW) is a different station from a shorter site name (Velmor): a prefix the other way
    round is allowed for one extra character only."""
    if not c or not n:
        return 0
    if c == n:
        return 3
    if (len(c) >= min_prefix and n.startswith(c)) or (len(n) >= min_prefix and c.startswith(n) and len(c) - len(n) <= 1):
        return 2
    if len(c) >= min_abbrev and c[:2] == n[:2] and len(n) <= 3 * len(c) and is_subseq(c, n):
        return 1
    return 0


def kvs(text: object, volts: bool = True) -> list[float]:
    """Voltage levels in kV from a tag: OSM's `voltage` is in volts (`138000;345000`), so values below 1000 are left
    out; with `volts=False` the numbers are kV already (`138/69`)."""
    nums = [float(v) for v in re.findall(r"\d+(?:\.\d+)?", str(text if text is not None else ""))]
    return [v / 1000 for v in nums if v >= 1000] if volts else [v for v in nums if v > 0]


def kv_match(a: float, b: float, rel: float = 0.06) -> bool:
    """Two levels are one class (69 and 66, 138 and 132 are not; 345 and 345 are) within `rel` of `b`."""
    return abs(a - b) <= rel * b


@dataclass(frozen=True)
class Lexicon:
    """One owner's naming rules (module docstring). Immutable; `with_` gives a changed copy."""

    owner: str = "default"
    drop: tuple[str, ...] = STATION_WORDS
    expand: Mapping[str, str] = field(default_factory=dict)
    suffixes: tuple[str, ...] = ()
    min_stem: int = 3  # a suffix is cut only when this much code is left
    stem: str = r"[A-Z]*"  # the station part at the start of a bus name, after `stem_strip`
    stem_strip: str = r"^L_"
    min_prefix: int = MIN_PREFIX
    min_abbrev: int = MIN_ABBREV

    def __post_init__(self):
        object.__setattr__(self, "expand", {str(k).upper(): str(v).upper() for k, v in dict(self.expand).items()})
        object.__setattr__(self, "_drop", re.compile(r"\b(" + "|".join(self.drop) + r")\b") if self.drop else None)
        object.__setattr__(self, "_stem", re.compile(self.stem))

    def __hash__(self):
        return hash((self.owner, self.drop, tuple(sorted(self.expand.items())), self.suffixes, self.stem))

    def with_(self, **changes) -> "Lexicon":
        from dataclasses import replace

        return replace(self, **changes)

    # ---- one name ----------------------------------------------------------------------------------------------
    def _upper(self, name: object) -> str:
        s = fold(name).upper()
        if self.expand:
            s = re.sub(r"[A-Z0-9]+", lambda m: self.expand.get(m.group(0), m.group(0)), s)
        return s

    def norm(self, name: object) -> str:
        """The compare form: accents folded, parentheses and kV tags (a number and `KV` ending the word) out, `&` as
        AND, abbreviations expanded, station words dropped, then letters and digits only. Not a string, or blank: ""."""
        if not isinstance(name, str) or not name.strip():
            return ""
        s = re.sub(r"\(.*?\)|" + _KV, " ", self._upper(name))
        s = s.replace("&", " AND ")
        if self._drop is not None:
            s = self._drop.sub(" ", s)
        return code_key(s)

    def words(self, name: object) -> frozenset:
        """A name's words, order aside, without the station words (`QUARLOW NORTHWEST` = `Northwest Quarlow`)."""
        s = re.sub(r"\(.*?\)|" + _KV, " ", self._upper(name)).replace("&", " AND ")
        if self._drop is not None:
            s = self._drop.sub(" ", s)
        return frozenset(re.findall(r"[A-Z0-9]+", s))

    def code_names(self, code: str) -> list[str]:
        """What a code stands for by itself: its key, and its stem without a yard-type suffix."""
        c = code_key(code)
        out = [c]
        for x in self.suffixes:
            if c.endswith(x) and len(c) - len(x) >= self.min_stem:
                out.append(c[: -len(x)])
        return list(dict.fromkeys(out))

    def bus_stem(self, bus: str) -> str:
        """The station part of a bus name: `ZEPHQRY_8` → ZEPHQRY, `L_QUILLOX5_1Y` → QUILLOX, `XANDPK1_8` → XANDPK."""
        s = re.sub(self.stem_strip, "", str(bus).upper()) if self.stem_strip else str(bus).upper()
        m = self._stem.match(s)
        return m.group(0) if m else ""

    def tier(self, c: str, n: str) -> int:
        return name_tier(c, n, self.min_prefix, self.min_abbrev)


@dataclass(frozen=True)
class Lexicons:
    """Lexicons by owner, with a default for an owner that has none."""

    default: Lexicon = Lexicon()
    owners: Mapping[str, Lexicon] = field(default_factory=dict)

    def for_owner(self, owner: str | None) -> Lexicon:
        return self.owners.get(owner, self.default) if owner else self.default

    def owner_of(self, text: str, sep: str = r"[:\s]") -> str | None:
        """The owner prefix of a constraint or flowgate string (`QXA ZVB:…`, `EES:…`) when it has a lexicon."""
        m = re.match(r"\s*([A-Z][A-Z0-9_]*)" + sep, str(text).upper())
        return m.group(1) if m and m.group(1) in self.owners else None


# ---- the code side -----------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class FilingNames:
    """A filing record that names two stations next to their codes (a line's two ends)."""

    record: str
    from_code: str
    to_code: str
    from_name: str
    to_name: str


def _fits(lex: Lexicon, own: Mapping[str, set], code: str, name: object) -> int:
    """How well a filing's name fits a code's own names: the tier either way round, or exact (3) when both have the
    same two or more words in another order."""
    n, w = (lex.norm(name), lex.words(name)) if isinstance(name, str) else ("", frozenset())
    if not n:
        return 0
    return max((max(lex.tier(c, n), lex.tier(n, c), 3 if len(w) >= 2 and w == cw else 0) for c, cw in own.get(code, ())),
               default=0)


def _swapped(lex: Lexicon, own: Mapping[str, set], a: str, b: str, na: str, nb: str) -> bool:
    """A record names its two codes the other way round: each name fits the other code at prefix or better (or in
    another word order) and neither fits its own."""
    if not (a and b and na and nb) or a == b or a not in own or b not in own:
        return False
    return (_fits(lex, own, b, na) >= 2 and _fits(lex, own, a, nb) >= 2 and not _fits(lex, own, a, na)
            and not _fits(lex, own, b, nb))


def code_side_names(codes: Iterable[str], lexicon: Lexicon, bus_names: Iterable[tuple[str, str]] = (),
                    filings: Iterable[FilingNames] = (), decoded: Iterable[tuple[str, str]] = (),
                    report: dict | None = None, bus_source: str = "psse") -> dict[str, dict[str, str]]:
    """Code → {normalised name: source}, in this order:

    1. the code itself and its stem (`Lexicon.code_names`, source "code");
    2. the station part of each of its bus names (`"<bus_source> <bus>"`, at least `min_abbrev` long);
    3. the names filing records give next to it (`"filing <record>"`). A record whose two names each fit the other
       code and not their own is read the other way round (`report["filing_names_swapped"]`); a name that is
       exactly another code's own (at least MIN_OTHER long) and fits none of this code's is that station's,
       mis-attributed, and left out (`report["filing_names_misattributed"]`);
    4. decoded names (`"decoder <name>"`): a decoder's spelling of a code, also part of what the code is "called"
       when the filings are checked.
    """
    lex = lexicon
    rep = {} if report is None else report
    names: dict[str, dict[str, str]] = defaultdict(dict)
    for s in dict.fromkeys(c for c in codes if c is not None and str(c) != ""):
        for c in lex.code_names(s):
            names[s].setdefault(c, "code")
    n_bus = 0
    for s, b in dict.fromkeys((s, b) for s, b in bus_names if s in names and b):
        st = lex.bus_stem(b)
        if len(st) >= lex.min_abbrev and st not in names[s]:
            names[s][st] = f"{bus_source} {b}"
            n_bus += 1
    rep["psse_names"] = n_bus
    dec = []
    for code, name in decoded:
        nm = lex.norm(re.sub(r"\(.*?\)", " ", str(name)))
        if code in names and nm:
            dec.append((code, nm, name))
    own = {s: {(n, frozenset({n})) for n in v} for s, v in names.items()}
    for code, nm, name in dec:
        own[code].add((nm, lex.words(name)))
    swapped, misattributed, n_rec = [], [], 0
    recs = list(filings)
    fixed = []
    for r in recs:
        if _swapped(lex, own, r.from_code, r.to_code, r.from_name, r.to_name):
            swapped.append(str(r.record))
            r = FilingNames(r.record, r.from_code, r.to_code, r.to_name, r.from_name)
        fixed.append(r)
    owner_of: dict[str, set[str]] = defaultdict(set)
    for c, v in own.items():
        for n, _ in v:
            if len(n) >= MIN_OTHER:
                owner_of[n].add(c)
    for side in ("from", "to"):
        for r in fixed:
            code, name = getattr(r, f"{side}_code"), getattr(r, f"{side}_name")
            if not code or not name:
                continue
            nm = lex.norm(name)
            if code in names and nm and nm not in names[code]:
                if owner_of.get(nm, set()) - {code} and not _fits(lex, own, code, name):
                    misattributed.append(str(r.record))
                    continue
                names[code][nm] = f"filing {r.record}"
                n_rec += 1
    rep["filing_names"] = n_rec
    rep["filing_names_swapped"] = sorted(swapped)
    rep["filing_names_misattributed"] = sorted(set(misattributed))
    n_dec = 0
    for code, nm, name in dec:
        if nm not in names[code]:
            names[code][nm] = f"decoder {name}"
            n_dec += 1
    rep["decoder_names"] = n_dec
    return dict(names)


__all__ = ["Lexicon", "Lexicons", "FilingNames", "STATION_WORDS", "MIN_ABBREV", "MIN_PREFIX", "MIN_OTHER", "TIER_NAMES",
           "code_key", "is_subseq", "name_tier", "kvs", "kv_match", "code_side_names"]
