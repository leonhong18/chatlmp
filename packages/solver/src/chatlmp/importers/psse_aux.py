"""PSS/E auxiliary files: contingencies (.con), monitored elements (.mon) and subsystems (.sub).

Three layers, each usable on its own:

* parse   -- `read_con` / `read_mon` / `read_sub`: text -> case-independent dataclasses + an `ImportReport`.
* write   -- `write_con` / `write_mon` / `write_sub`: dataclasses -> text, with parse(write(parse(x))) == parse(x)
  for everything the parser understands (lines it does not understand are reported and dropped; contingency
  actions it parses but cannot simulate are written back verbatim).
* resolve -- `resolve_subsystem` / `resolve_contingencies` / `resolve_monitor`: map the parsed files onto a
  `Case`'s bus, branch and generator rows. `load_aux` does all three for a case.

Lexing (all three files): keywords are case-insensitive, whitespace and commas separate tokens, labels may be
quoted ('...' or "...") or bare, a line whose first token is `COM` is a comment, and an unquoted `/` starts a
comment. A top-level `END` ends the file (later lines are reported and ignored); the END of a SKIP block closes
only that block, and a SKIP block without one closes at the next statement (CONTINGENCY, MONITOR, SUBSYSTEM, ...).
Bus identifiers are numbers or quoted extended names ('NAME    345.00'), resolved by name + base kV.

Syntax. The PSS/E Program Operation Manual is not public, so the forms below come from public secondary
sources where we found them and are otherwise best-effort reconstructions of the POM wording:

  .con  confirmed  CONTINGENCY label / ... / END; END closing the file                         [forum, PW]
        confirmed  OPEN|TRIP BRANCH FROM BUS i TO BUS j CKT c                                    [forum]
        confirmed  REMOVE MACHINE|UNIT id FROM BUS i; REMOVE LOAD id FROM BUS i;
                   REMOVE SHUNT id FROM BUS i; DISCONNECT|OPEN BUS i; CLOSE BRANCH ...; CKT &1     [research]
        confirmed  SINGLE BRANCH IN SUBSYSTEM X; SINGLE MACHINE|UNIT IN SUBSYSTEM X;
                   SINGLE TIE FROM SUBSYSTEM X                                                   [forum, research]
        forum      SKIP / i TO j [CKT c] / END (also `SKIP LINE FROM BUS i TO BUS j CKT c ... END` on one line):
                   branches no automatic form takes out                                           [forum]
        best-effort LINE / CIRCUIT synonyms, 3-winding FROM BUS i TO BUS j TO BUS k, DISCONNECT BRANCH,
                   SET|CHANGE|ALTER|MODIFY BUS i LOAD TO v [MW|PERCENT],
                   INCREASE|DECREASE|RAISE|REDUCE BUS i LOAD BY v [...], MOVE v [MW|PERCENT] LOAD FROM BUS i
                   TO BUS j, BLOCK TWOTERMDC 'name'; DOUBLE BRANCH / PARALLEL BRANCHES IN SUBSYSTEM X;
                   automatic forms with IN AREA n / IN ZONE n instead of a subsystem.
  .mon  confirmed  MONITOR BRANCHES IN AREA n; MONITOR VOLTAGE RANGE ALL BUSES lo hi;
                   MONITOR VOLTAGE DEVIATION ALL BUSES drop [rise]; one END at the end             [forum]
        confirmed  MONITOR BRANCHES IN SUBSYSTEM X [KVRANGE lo hi];
                   MONITOR VOLTAGE RANGE SUBSYSTEM X [KV kv] lo hi [elo ehi]                      [research]
        forum      SKIP / i TO j / END: branches left unmonitored, wherever the block stands         [forum]
        best-effort MONITOR TIES FROM SUBSYSTEM X; MONITOR ALL BRANCHES; MONITOR BRANCH|LINE FROM BUS i TO
                   BUS j [TO BUS k] [CKT c]; VOLTAGE RANGE|DEVIATION BUS i ...; INTERFACE label [rating]
                   / [MONITOR] BRANCH FROM BUS i TO BUS j [CKT c] [weight] / END. No public source shows an
                   interface rating, so a trailing number (or `RATING r`) on the INTERFACE line is our
                   extension. INCLUDE lines are skipped with a warning.
  .sub  confirmed  SUBSYSTEM label / AREA n / JOIN label / ... / END / END                        [forum]
        forum      SKIP n: a bus left out of the subsystem (or of the JOIN group it stands in)    [forum]
        best-effort a bare SKIP opening a block of such buses, closed by END.
        best-effort BUS n, BUSES a TO b, AREAS a TO b, ZONE(S), OWNER(S), KV kv, KV a b and KVRANGE a b.

  [forum] for SKIP: https://psspy.org/psse-help-forum/question/9168/ (.con, the block the PSS/E 34 manual gives)
          and https://psspy.org/psse-help-forum/question/11768/ (.mon and .sub). Neither says what SKIP does;
          leaving the listed elements out is what both posters expected. A SKIP inside a CONTINGENCY or
          INTERFACE block is not applied (a warning).

  [forum] psspy.org PSS/E user forum, e.g. https://psspy.org/psse-help-forum/question/6893/contingency-monitor/
          and https://psspy.org/psse-help-forum/question/1813/ ; [PW] PowerWorld Simulator help, "PSS/E
          Contingency Format"; [research] public sources (PowerWorld help, Sienna's parser, forum posts) read when
          this reader was written, not re-checked since.

Semantics (chosen, documented):

* A subsystem is the union of its BUS/AREA/ZONE/OWNER/KV records; a JOIN group is the intersection of its
  record kinds (a union within one kind), and joins are unioned into the subsystem.
* "IN subsystem" means every terminal of the element is in it; "TIES FROM subsystem" means some terminals
  are in and some are out (so SINGLE BRANCH and SINGLE TIE do not overlap, as in PSS/E's wording).
* A three-winding transformer (`case.meta["psse"]["xfmr3"]`) and a multi-section line
  (`case.meta["psse"]["multisection"]`) are one outage element: opening it opens every leg/section.
* Bus numbers are the RAW file's. Where v35 node-breaker data merged a bus into another
  (`case.meta["psse"]["bus_alias"]`), the number names the bus it merged into; equipment a terminal record or an
  open switching device moved to another bus is found by its file buses (`case.meta["psse"]["file_ends"]`); and a
  bus also stands for the parts open switching devices split off it (`case.meta["psse"]["split_buses"]`) in
  DISCONNECT BUS and in subsystems.
* Automatic contingencies get descriptive names, not PSS/E's numbered labels: `SINGLE BRANCH 101-102(1)`,
  `SINGLE BRANCH 101-102-103(1)` (3-winding), `SINGLE TIE ...`, `DOUBLE BRANCH a + b`,
  `PARALLEL 101-102`, `SINGLE UNIT 101(1)`. A later automatic spec that would repeat the same outage set is
  skipped (counted in the report). DOUBLE BRANCH stops at `DOUBLE_CAP` pairs with a warning.
* After OPEN, TRIP, DISCONNECT or REMOVE the element keyword comes first (BUS for a bus outage): `TRIP GENERATOR 1
  AT BUS 6` is an action the studio does not simulate, never an outage of bus 6.
* An omitted circuit/machine id means '1' (or the only element there); ids compare stripped, upper-cased and
  without leading zeros ('01' == '1').
* Monitored branches default to every rated branch (RATE_A > 0) when the file names no branch monitor, or when
  its branch monitors select none (an unknown subsystem: a warning); monitored buses default to all buses the same
  way. Voltage-deviation monitors are read and resolved, but N-1 does not check them (a warning). Interface
  weights are signed: +w when the member's listed FROM bus is the row's F_BUS, -w when the row is stored reversed,
  so sum(weight * Pf) is the flow in the listed direction.
"""
from __future__ import annotations

import itertools
import re
from collections import defaultdict
from dataclasses import dataclass, field

import numpy as np

from ..model.case import (BASE_KV, BR_STATUS, BS, BUS_AREA, F_BUS, GEN_BUS, GEN_STATUS, GS, PD, QD, RATE_A,
                          T_BUS, VMAX, VMIN, ZONE, Case)
from .report import EXAMPLES, ImportReport

DOUBLE_CAP = 20_000

BusRef = int | str  # bus number, or an extended name 'NAME  BASEKV'


# ---- parsed structures --------------------------------------------------------------------------------
@dataclass(frozen=True)
class Selector:
    """What an automatic spec or monitor line ranges over: subsystem | area | zone | owner | bus | all."""

    kind: str
    value: object = None
    kv: tuple[float, float] | None = None  # optional KV / KVRANGE filter on the buses


@dataclass
class Subsystem:
    name: str
    buses: set = field(default_factory=set)  # bus numbers or extended names
    bus_ranges: list[tuple[int, int]] = field(default_factory=list)
    areas: set[int] = field(default_factory=set)
    zones: set[int] = field(default_factory=set)
    owners: set[int] = field(default_factory=set)
    kv_ranges: list[tuple[float, float]] = field(default_factory=list)
    joins: list["Subsystem"] = field(default_factory=list)  # each an intersection group
    skipped: set = field(default_factory=set)  # SKIP n: buses left out (of the subsystem, or of this JOIN group)


@dataclass
class BranchRef:
    buses: tuple  # 2 buses, or 3 for a three-winding transformer
    ckt: str | None = None


@dataclass
class InterfaceMember:
    branch: BranchRef
    weight: float = 1.0


@dataclass
class Interface:
    name: str
    members: list[InterfaceMember] = field(default_factory=list)
    rating: float | None = None


@dataclass
class VoltageMonitor:
    selector: Selector
    low: float  # vmin for a range, drop for a deviation
    high: float | None  # vmax for a range, rise (optional) for a deviation
    emergency: tuple[float, float] | None = None  # second (emergency) range pair, kept but not applied


@dataclass
class MonitorSpec:
    branch_sets: list[Selector] = field(default_factory=list)  # MONITOR BRANCHES IN ...
    tie_sets: list[Selector] = field(default_factory=list)  # MONITOR TIES FROM ...
    branches: list[BranchRef] = field(default_factory=list)  # MONITOR BRANCH FROM BUS ...
    voltage_ranges: list[VoltageMonitor] = field(default_factory=list)
    voltage_deviations: list[VoltageMonitor] = field(default_factory=list)
    interfaces: list[Interface] = field(default_factory=list)
    skipped: list[BranchRef] = field(default_factory=list)  # SKIP ... END: branches left unmonitored


_OPEN_VERBS = {"OPEN", "TRIP", "DISCONNECT", "REMOVE"}
_SIMULATED = {"branch", "transformer3", "unit", "bus"}


@dataclass
class Action:
    verb: str  # OPEN, TRIP, DISCONNECT, CLOSE, REMOVE, SET, CHANGE, ALTER, INCREASE, DECREASE, MOVE, ...
    element: str  # branch | transformer3 | unit | bus | load | shunt | swshunt | dc | other
    buses: tuple = ()
    ident: str | None = None  # circuit, machine/load/shunt id, or dc name
    value: float | None = None
    unit: str | None = None  # MW | MVAR | PERCENT | PU
    text: str = field(default="", compare=False)  # the source line

    @property
    def supported(self) -> bool:
        """Whether the studio can simulate it (opening branches, tripping units, isolating buses)."""
        return self.verb in _OPEN_VERBS and self.element in _SIMULATED


@dataclass
class Contingency:
    name: str
    actions: list[Action] = field(default_factory=list)


@dataclass
class AutoSpec:
    kind: str  # single_branch | double_branch | parallel_branch | single_tie | single_unit | skip | other
    selector: Selector | None = None
    text: str = field(default="", compare=False)
    branches: list[BranchRef] = field(default_factory=list)  # a SKIP block's: left out of every automatic spec


@dataclass
class ResolvedContingency:
    name: str
    branches: list[int]
    gens: list[int]
    other: list[str]  # actions kept but not simulated, human-readable (they reach the N-1 rows as not_simulated)
    source: str  # "explicit" or the automatic spec it came from


@dataclass
class ResolvedMonitor:
    branches: np.ndarray  # bool per branch row
    buses: np.ndarray  # bool per bus row
    vmin: np.ndarray
    vmax: np.ndarray
    dv_drop: np.ndarray  # NaN where no deviation monitor applies
    dv_rise: np.ndarray
    interfaces: list[dict]  # {"name", "branches": [rows], "weights": [signed], "rating", "missing": [members]}


# ---- lexing -----------------------------------------------------------------------------------------
@dataclass(frozen=True)
class _Tok:
    v: str
    quoted: bool

    @property
    def u(self) -> str:  # keyword view: quoted tokens never match a keyword
        return "" if self.quoted else self.v.upper()


_TOKEN = re.compile(r"'([^']*)'?|\"([^\"]*)\"?|([^\s,'\"]+)")


def _strip_comment(line: str) -> str:
    quote = None
    for i, ch in enumerate(line):
        if quote:
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
        elif ch == "/":
            return line[:i]
    return line


def _lines(text: str):
    """(line number, body, tokens) for every non-blank, non-comment line."""
    for n, raw in enumerate(text.removeprefix("\ufeff").splitlines(), 1):
        body = _strip_comment(raw).strip()
        if not body:
            continue
        toks = []
        for m in _TOKEN.finditer(body):
            if m.group(3) is not None:
                toks.append(_Tok(m.group(3), False))
            else:
                toks.append(_Tok(m.group(1) if m.group(1) is not None else m.group(2), True))
        if toks and toks[0].u != "COM":
            # Keep quoted text byte-exact; collapse runs of spaces elsewhere.
            yield n, body if ("'" in body or '"' in body) else " ".join(body.split()), toks


def _num(t: _Tok | None) -> float | None:
    if t is None or t.quoted:
        return None
    try:
        return float(t.v)
    except ValueError:
        return None


def _int(t: _Tok | None) -> int | None:
    if t is None:
        return None
    try:
        f = float(t.v)
    except ValueError:
        return None
    return int(f) if f.is_integer() else None


def _busref(t: _Tok) -> BusRef:
    i = _int(t)
    return i if i is not None else t.v.strip()


def _label(toks: list[_Tok], stop_at_number: bool = False) -> tuple[str, list[_Tok]]:
    """A label (quoted, or bare words) and the tokens after it."""
    if not toks:
        return "", []
    if toks[0].quoted:
        return toks[0].v.strip(), toks[1:]
    i = 1
    while i < len(toks) and not toks[i].quoted and not (
            stop_at_number and (_num(toks[i]) is not None or toks[i].u == "RATING")):
        i += 1
    return " ".join(t.v for t in toks[:i]), toks[i:]


def _kv_filter(toks: list[_Tok], i: int) -> tuple[tuple[float, float] | None, int]:
    """Optional `KV kv` or `KVRANGE lo hi` after a selector."""
    if i < len(toks) and toks[i].u == "KVRANGE" and _num(toks[i + 1] if i + 1 < len(toks) else None) is not None \
            and _num(toks[i + 2] if i + 2 < len(toks) else None) is not None:
        lo, hi = _num(toks[i + 1]), _num(toks[i + 2])
        return (min(lo, hi), max(lo, hi)), i + 3
    if i < len(toks) and toks[i].u == "KV" and _num(toks[i + 1] if i + 1 < len(toks) else None) is not None:
        v = _num(toks[i + 1])
        return (v, v), i + 2
    return None, i


def _selector(toks: list[_Tok], i: int) -> tuple[Selector | None, int]:
    if i >= len(toks):
        return None, i
    k, nxt = toks[i].u, (toks[i + 1] if i + 1 < len(toks) else None)
    if k == "ALL":
        j = i + 1
        if j < len(toks) and toks[j].u in ("BUSES", "BRANCHES", "LINES"):
            j += 1
        sel, j2 = Selector("all"), j
    elif k == "SUBSYSTEM" and nxt is not None:
        sel, j2 = Selector("subsystem", nxt.v.strip()), i + 2
    elif k in ("AREA", "ZONE", "OWNER") and _int(nxt) is not None:
        sel, j2 = Selector(k.lower(), _int(nxt)), i + 2
    elif k == "BUS" and nxt is not None:
        sel, j2 = Selector("bus", _busref(nxt)), i + 2
    else:
        return None, i
    kv, j3 = _kv_filter(toks, j2)
    if kv is not None:
        sel = Selector(sel.kind, sel.value, kv)
    return sel, j3


_ELEMENT = {"BRANCH": "branch", "BRANCHES": "branch", "LINE": "branch", "LINES": "branch",
            "UNIT": "unit", "MACHINE": "unit", "LOAD": "load", "SHUNT": "shunt", "FXSHUNT": "shunt",
            "SWSHUNT": "swshunt", "TWOTERMDC": "dc", "MULTITERMDC": "dc", "VSCDC": "dc", "DCLINE": "dc"}
_STOP = {"FROM", "TO", "ON", "AT", "BUS", "IN", "BY", "CKT", "CIRCUIT", "ID"}
_UNITS = {"MW", "MVAR", "PERCENT", "%", "PU"}


def _element(toks: list[_Tok], strict: bool = False) -> tuple[str, tuple, str | None, float | None, str | None]:
    """Generic element phrase: element keyword, BUS refs, CKT/id, TO/BY value and unit. `strict` (after OPEN, TRIP,
    DISCONNECT or REMOVE): the phrase must start with its element keyword, or with BUS for a bus; anything else
    (`TRIP GENERATOR 1 AT BUS 6`, `REMOVE INDUCTION MACHINE 1 ...`) is an `other` element, never a bus outage or the
    unit a later keyword names."""
    element = ident = value = unit = None
    buses: list = []
    i = 0
    while i < len(toks):
        t = toks[i]
        k = t.u
        nxt = toks[i + 1] if i + 1 < len(toks) else None
        if k == "BUS" and nxt is not None:
            buses.append(_busref(nxt))
            i += 2
        elif k in ("CKT", "CIRCUIT", "ID") and nxt is not None:
            ident = nxt.v.strip()
            i += 2
        elif k in _ELEMENT and element is None:
            element = _ELEMENT[k]
            i += 1
            if element != "branch" and nxt is not None and nxt.u not in _STOP:
                ident = nxt.v.strip()
                i += 1
        elif k in ("TO", "BY") and value is None and _num(nxt) is not None:
            value = _num(nxt)
            i += 2
        elif k in _UNITS and unit is None and value is not None:
            unit = "PERCENT" if k == "%" else k
            i += 1
        elif value is None and _num(t) is not None:
            value = _num(t)
            i += 1
        else:
            i += 1
    if strict and toks and toks[0].u not in _ELEMENT and toks[0].u != "BUS":
        element = "other"
    if element is None:
        element = "bus" if buses else "other"
    if element == "branch" and len(buses) == 3:
        element = "transformer3"
    return element, tuple(buses), ident, value, unit


def _end_of_file(report: ImportReport, n: int, body: str) -> None:
    report.warn("lines after the final END are ignored", key="after-end", example=f"line {n}: {body}")


def _ref_bus(toks: list[_Tok], i: int) -> tuple[BusRef | None, int]:
    if i < len(toks) and toks[i].u == "BUS":
        i += 1
    if i >= len(toks) or not (toks[i].quoted or _int(toks[i]) is not None):
        return None, i
    return _busref(toks[i]), i + 1


def _branch_refs(toks: list[_Tok]) -> list[BranchRef] | None:
    """Branches as SKIP blocks list them: `i TO j [TO k] [CKT c]`, with or without BRANCH|LINE, FROM and BUS words
    (`LINE FROM BUS i TO BUS j CKT c`), several to a line. None when the line holds anything else."""
    refs: list[BranchRef] = []
    i = 0
    while i < len(toks):
        if toks[i].u in ("BRANCH", "LINE"):
            i += 1
        if i < len(toks) and toks[i].u == "FROM":
            i += 1
        b, i = _ref_bus(toks, i)
        if b is None:
            return None
        buses = [b]
        while i < len(toks) and toks[i].u == "TO":
            b, i = _ref_bus(toks, i + 1)
            if b is None:
                return None
            buses.append(b)
        if len(buses) not in (2, 3):
            return None
        ckt = None
        if i + 1 < len(toks) and toks[i].u in ("CKT", "CIRCUIT", "ID"):
            ckt, i = toks[i + 1].v.strip(), i + 2
        refs.append(BranchRef(tuple(buses), ckt))
    return refs


def _skip_line(toks: list[_Tok], into: list[BranchRef], report: ImportReport, where: str) -> bool:
    """One line of a SKIP block (the SKIP line itself without its keyword, too): its branches go into `into`. True
    when the line closes the block (an END, alone or last on the line)."""
    end = bool(toks) and toks[-1].u == "END"
    body = toks[:-1] if end else toks
    if body:
        refs = _branch_refs(body)
        if refs is None:
            report.warn("SKIP line not understood; skipped", key="skip-line", example=where)
        else:
            into.extend(refs)
    return end


# Statements that cannot stand inside a SKIP block: one closes a block whose END is missing (with a warning).
_CON_TOP = {"CONTINGENCY", "SINGLE", "DOUBLE", "PARALLEL", "TRIPLE", "INCLUDE"}
_MON_TOP = {"MONITOR", "INTERFACE", "INCLUDE"}
_SUB_TOP = {"SUBSYSTEM", "JOIN", "INCLUDE"}


def _no_end(report: ImportReport, where: str) -> None:
    report.warn("SKIP block without END: closed at the next statement", key="skip-no-end", example=where)


def _skip_text(b: BranchRef) -> str:
    ckt = "" if b.ckt is None else f" CKT {_id_text(b.ckt)}"
    return " TO ".join(_bus_text(x) for x in b.buses) + ckt


# ---- .sub -------------------------------------------------------------------------------------------
def read_sub(text: str) -> tuple[list[Subsystem], ImportReport]:
    report = ImportReport(format="psse-sub")
    subs: list[Subsystem] = []
    cur: Subsystem | None = None
    join: Subsystem | None = None
    skipping: Subsystem | None = None  # inside a bare SKIP ... END block: its buses are left out of this one
    done = False
    first_at: dict[str, int] = {}  # label (as references match it, `_find_sub`) -> the line of its first block
    for n, body, toks in _lines(text):
        if done:
            _end_of_file(report, n, body)
            continue
        k = toks[0].u
        if skipping is not None and k in _SUB_TOP:
            _no_end(report, f"line {n}: {body}")
            skipping = None
        if skipping is not None:
            if k == "END":
                skipping = None
            elif not _skip_buses(skipping, toks):
                report.warn("SKIP line not understood; skipped", key="skip-line", example=f"line {n}: {body}")
            continue
        if cur is None:
            if k == "END":
                done = True
            elif k == "SUBSYSTEM":
                cur = Subsystem(_label(toks[1:])[0])
                key = cur.name.strip().upper()
                if key in first_at:
                    report.warn("a SUBSYSTEM label defined twice: every reference uses the first block, the later "
                                "one is unused", key="sub-repeated",
                                example=f"{cur.name!r}: line {first_at[key]} and line {n}")
                first_at.setdefault(key, n)
            elif k == "INCLUDE":
                report.warn("INCLUDE lines are not followed", key="include", example=body)
            else:
                report.warn("line outside a SUBSYSTEM block skipped", key="outside", example=f"line {n}: {body}")
            continue
        target = join or cur
        if k == "END":
            if join is not None:
                cur.joins.append(join)
                report.count("joins")
                join = None
            else:
                subs.append(cur)
                report.count("subsystems")
                cur = None
        elif k == "JOIN":
            if join is not None:
                report.warn("nested JOIN groups are not supported; flattened into the outer JOIN", key="nested-join",
                            example=f"line {n}: {body}")
            else:
                join = Subsystem(_label(toks[1:])[0])
        elif k == "SKIP":
            if len(toks) == 1:
                skipping = target
            elif not _skip_buses(target, toks[1:]):
                report.warn("SKIP line not understood; skipped", key="skip-line", example=f"line {n}: {body}")
        elif not _sub_record(target, toks):
            report.warn("subsystem record not understood; skipped", key="sub-record", example=f"line {n}: {body}")
    if join is not None:
        cur.joins.append(join)
    if cur is not None:
        report.warn("file ends inside a SUBSYSTEM block", key="unterminated", example=cur.name)
        subs.append(cur)
        report.count("subsystems")
    return subs, report


def _skip_buses(s: Subsystem, toks: list[_Tok]) -> bool:
    """`SKIP n [n ...]` (or a line of a SKIP block): buses left out of `s`."""
    refs = [t for t in toks if t.u not in ("BUS", "BUSES")]
    if not refs or not all(t.quoted or _int(t) is not None for t in refs):
        return False
    s.skipped.update(_busref(t) for t in refs)
    return True


def _sub_record(s: Subsystem, toks: list[_Tok]) -> bool:
    k = toks[0].u
    rest = toks[1:]
    if k == "KV" and len(rest) == 1 and _num(rest[0]) is not None:  # one base kV
        s.kv_ranges.append((_num(rest[0]), _num(rest[0])))
        return True
    if k in ("KV", "KVRANGE") and len(rest) >= 2 and _num(rest[0]) is not None and _num(rest[1]) is not None:
        lo, hi = _num(rest[0]), _num(rest[1])
        s.kv_ranges.append((min(lo, hi), max(lo, hi)))
        return True
    if k in ("BUS", "BUSES") and len(rest) == 3 and rest[1].u == "TO" and _int(rest[0]) is not None \
            and _int(rest[2]) is not None:
        a, b = _int(rest[0]), _int(rest[2])
        s.bus_ranges.append((min(a, b), max(a, b)))
        return True
    if k in ("BUS", "BUSES") and rest:
        s.buses.update(_busref(t) for t in rest)
        return True
    group = {"AREA": s.areas, "AREAS": s.areas, "ZONE": s.zones, "ZONES": s.zones,
             "OWNER": s.owners, "OWNERS": s.owners}.get(k)
    if group is None or not rest:
        return False
    if len(rest) == 3 and rest[1].u == "TO" and _int(rest[0]) is not None and _int(rest[2]) is not None:
        a, b = sorted((_int(rest[0]), _int(rest[2])))
        group.update(range(a, b + 1))
        return True
    vals = [_int(t) for t in rest]
    if None in vals:
        return False
    group.update(vals)
    return True


def _runs(values: set[int]) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    for v in sorted(values):
        if out and v == out[-1][1] + 1:
            out[-1] = (out[-1][0], v)
        else:
            out.append((v, v))
    return out


def _sub_lines(s: Subsystem, indent: str) -> list[str]:
    lines = [f"{indent}BUS {_bus_text(b)}" for b in sorted(s.buses, key=lambda b: (isinstance(b, str), str(b)))]
    lines += [f"{indent}BUSES {a} TO {b}" for a, b in s.bus_ranges]
    for one, many, values in (("AREA", "AREAS", s.areas), ("ZONE", "ZONES", s.zones),
                              ("OWNER", "OWNERS", s.owners)):
        for a, b in _runs(values):
            lines.append(f"{indent}{one} {a}" if a == b else f"{indent}{many} {a} TO {b}")
    lines += [f"{indent}KVRANGE {_fmt(lo)} {_fmt(hi)}" for lo, hi in s.kv_ranges]
    for j in s.joins:
        lines.append(f"{indent}JOIN {_q(j.name)}")
        lines += _sub_lines(j, indent + "  ")
        lines.append(f"{indent}END")
    lines += [f"{indent}SKIP {_bus_text(b)}" for b in sorted(s.skipped, key=lambda b: (isinstance(b, str), str(b)))]
    return lines


def write_sub(subsystems: list[Subsystem]) -> str:
    lines: list[str] = []
    for s in subsystems:
        lines.append(f"SUBSYSTEM {_q(s.name)}")
        lines += _sub_lines(s, "  ")
        lines.append("END")
    lines.append("END")
    return "\n".join(lines) + "\n"


# ---- .mon -------------------------------------------------------------------------------------------
def read_mon(text: str) -> tuple[MonitorSpec, ImportReport]:
    report = ImportReport(format="psse-mon")
    spec = MonitorSpec()
    itf: Interface | None = None
    skip: list[BranchRef] | None = None  # inside a SKIP block
    ignoring = False  # inside a SKIP block that is not applied (one inside an INTERFACE block)
    done = False
    for n, body, toks in _lines(text):
        if done:
            _end_of_file(report, n, body)
            continue
        k = toks[0].u
        where = f"line {n}: {body}"
        if (skip is not None or ignoring) and k in _MON_TOP:
            _no_end(report, where)
            skip, ignoring = None, False
        if skip is not None:
            if _skip_line(toks, skip, report, where):
                skip = None
        elif ignoring:
            ignoring = k != "END"
        elif k == "SKIP":
            if itf is not None:
                report.warn("SKIP inside an INTERFACE block is not applied", key="skip-in-block", example=where)
                ignoring = toks[-1].u != "END"
            else:
                report.count("skip blocks")
                if not _skip_line(toks[1:], spec.skipped, report, where):
                    skip = spec.skipped
        elif k == "INCLUDE":
            report.warn("INCLUDE lines are not followed", key="include", example=body)
        elif itf is not None:
            if k == "END":
                spec.interfaces.append(itf)
                report.count("interfaces")
                itf = None
                continue
            rest = toks[1:] if k == "MONITOR" else toks
            if rest and rest[0].u in ("BRANCH", "LINE"):
                element, buses, ckt, value, _ = _element(rest)
                if element in ("branch", "transformer3") and len(buses) >= 2:
                    itf.members.append(InterfaceMember(BranchRef(buses, ckt), 1.0 if value is None else value))
                    report.count("interface members")
                    continue
            report.warn("interface member not understood; skipped", key="itf-member", example=where)
        elif k == "END":
            done = True
        elif k == "INTERFACE":
            name, rest = _label(toks[1:], stop_at_number=True)
            if rest and rest[0].u == "RATING":
                rest = rest[1:]
            itf = Interface(name, rating=_num(rest[0]) if rest else None)
        elif k == "MONITOR" and _mon_line(spec, toks[1:], report):
            pass
        else:
            report.warn("monitor line not understood; skipped", key="mon-line", example=where)
    if itf is not None:
        report.warn("file ends inside an INTERFACE block", key="unterminated", example=itf.name)
        spec.interfaces.append(itf)
        report.count("interfaces")
    return spec, report


def _mon_line(spec: MonitorSpec, toks: list[_Tok], report: ImportReport) -> bool:
    if not toks:
        return False
    k = toks[0].u
    k2 = toks[1].u if len(toks) > 1 else ""
    if k in ("BRANCHES", "LINES") and k2 == "IN" or k == "ALL" and k2 in ("BRANCHES", "LINES"):
        sel, j = _selector(toks, 2 if k != "ALL" else 0)
        if sel is None or j != len(toks):
            return False
        spec.branch_sets.append(sel)
        report.count("branch set monitors")
        return True
    if k in ("TIES", "TIE") and k2 == "FROM":
        sel, j = _selector(toks, 2)
        if sel is None or j != len(toks):
            return False
        spec.tie_sets.append(sel)
        report.count("tie monitors")
        return True
    if k in ("BRANCH", "LINE"):
        element, buses, ckt, value, _ = _element(toks)
        if element not in ("branch", "transformer3") or len(buses) < 2 or value is not None:
            return False
        spec.branches.append(BranchRef(buses, ckt))
        report.count("explicit branch monitors")
        return True
    if k == "VOLTAGE" and k2 in ("RANGE", "DEVIATION"):
        sel, j = _selector(toks, 2)
        nums = [_num(t) for t in toks[j:]]
        if sel is None or None in nums:
            return False
        if k2 == "RANGE" and len(nums) in (2, 4):
            emergency = (nums[2], nums[3]) if len(nums) == 4 else None
            spec.voltage_ranges.append(VoltageMonitor(sel, nums[0], nums[1], emergency))
            report.count("voltage range monitors")
            return True
        if k2 == "DEVIATION" and len(nums) in (1, 2):
            spec.voltage_deviations.append(VoltageMonitor(sel, nums[0], nums[1] if len(nums) == 2 else None))
            report.count("voltage deviation monitors")
            return True
    return False


def write_mon(spec: MonitorSpec) -> str:
    lines = []
    if spec.skipped:
        lines += ["SKIP", *(f"  {_skip_text(b)}" for b in spec.skipped), "END"]
    for sel in spec.branch_sets:
        lines.append("MONITOR ALL BRANCHES" + _kv_text(sel.kv) if sel.kind == "all"
                     else f"MONITOR BRANCHES IN {_sel_text(sel)}")
    lines += [f"MONITOR TIES FROM {_sel_text(sel)}" for sel in spec.tie_sets]
    lines += [f"MONITOR {_branch_text(b)}" for b in spec.branches]
    for vm in spec.voltage_ranges:
        extra = f" {_fmt(vm.emergency[0])} {_fmt(vm.emergency[1])}" if vm.emergency else ""
        lines.append(f"MONITOR VOLTAGE RANGE {_sel_text(vm.selector)} {_fmt(vm.low)} {_fmt(vm.high)}{extra}")
    for vm in spec.voltage_deviations:
        rise = "" if vm.high is None else f" {_fmt(vm.high)}"
        lines.append(f"MONITOR VOLTAGE DEVIATION {_sel_text(vm.selector)} {_fmt(vm.low)}{rise}")
    for itf in spec.interfaces:
        rating = "" if itf.rating is None else f" {_fmt(itf.rating)}"
        lines.append(f"INTERFACE {_q(itf.name)}{rating}")
        for m in itf.members:
            weight = "" if m.weight == 1.0 else f" {_fmt(m.weight)}"
            lines.append(f"  MONITOR {_branch_text(m.branch)}{weight}")
        lines.append("END")
    lines.append("END")
    return "\n".join(lines) + "\n"


# ---- .con -------------------------------------------------------------------------------------------
_AUTO = {}
for _noun in ("BRANCH", "BRANCHES", "LINE", "LINES"):
    _AUTO[("SINGLE " + _noun, "IN")] = "single_branch"
    _AUTO[("DOUBLE " + _noun, "IN")] = "double_branch"
    _AUTO[("PARALLEL " + _noun, "IN")] = "parallel_branch"
for _noun in ("TIE", "TIES"):
    _AUTO[("SINGLE " + _noun, "FROM")] = "single_tie"
for _noun in ("UNIT", "UNITS", "MACHINE", "MACHINES"):
    _AUTO[("SINGLE " + _noun, "IN")] = "single_unit"
_AUTO_TEXT = {"single_branch": "SINGLE BRANCH IN", "double_branch": "DOUBLE BRANCH IN",
              "parallel_branch": "PARALLEL BRANCHES IN", "single_tie": "SINGLE TIE FROM",
              "single_unit": "SINGLE UNIT IN"}
_AUTO_FIRST = {"SINGLE", "DOUBLE", "PARALLEL", "BUS", "TRIPLE"}


def _auto(toks: list[_Tok], body: str) -> AutoSpec:
    i = 0
    while i < len(toks) and toks[i].u not in ("IN", "FROM"):
        i += 1
    kind = _AUTO.get((" ".join(t.u for t in toks[:i]), toks[i].u if i < len(toks) else ""))
    sel, j = _selector(toks, i + 1)
    if kind is None or sel is None or j != len(toks):
        return AutoSpec("other", None, body)
    return AutoSpec(kind, sel, body)


def read_con(text: str) -> tuple[list[Contingency], list[AutoSpec], ImportReport]:
    report = ImportReport(format="psse-con")
    cons: list[Contingency] = []
    autos: list[AutoSpec] = []
    cur: Contingency | None = None
    skip: AutoSpec | None = None  # inside a SKIP block
    ignoring = False  # inside a SKIP block that is not applied (one inside a CONTINGENCY block)
    done = False

    def close() -> None:
        cons.append(cur)
        report.count("contingencies")

    for n, body, toks in _lines(text):
        if done:
            _end_of_file(report, n, body)
            continue
        k = toks[0].u
        where = f"line {n}: {body}"
        if (skip is not None or ignoring) and k in _CON_TOP:
            _no_end(report, where)
            skip, ignoring = None, False
        if skip is not None:
            if _skip_line(toks, skip.branches, report, where):
                skip = None
        elif ignoring:
            ignoring = k != "END"
        elif k == "SKIP":
            if cur is not None:
                report.warn("SKIP inside a CONTINGENCY block is not applied", key="skip-in-block", example=where)
                ignoring = toks[-1].u != "END"
            else:
                spec = AutoSpec("skip", None, body)
                autos.append(spec)
                report.count("skip blocks")
                if not _skip_line(toks[1:], spec.branches, report, where):
                    skip = spec
        elif k == "INCLUDE":
            report.warn("INCLUDE lines are not followed", key="include", example=body)
        elif k == "CONTINGENCY":
            if cur is not None:
                report.warn("CONTINGENCY block without END; closed at the next CONTINGENCY", key="no-end",
                            example=cur.name)
                close()
            cur = Contingency(_label(toks[1:])[0])
        elif cur is None:
            if k == "END":
                done = True
            elif k in _AUTO_FIRST:
                spec = _auto(toks, body)
                autos.append(spec)
                report.count("automatic specs")
                if spec.kind == "other":
                    report.warn("automatic contingency form not supported; kept but not expanded",
                                key="auto-other", example=body)
            else:
                report.warn("line outside a CONTINGENCY block skipped", key="outside", example=where)
        elif k == "END":
            close()
            cur = None
        else:
            element, buses, ident, value, unit = _element(toks[1:], strict=k in _OPEN_VERBS)
            action = Action(k or toks[0].v, element, buses, ident, value, unit, body)
            cur.actions.append(action)
            report.count(f"action:{action.verb}")
            if not action.supported:
                report.count("unsupported actions")
                report.warn("contingency action the studio does not simulate (kept, flagged)", key="unsupported",
                            example=f"{cur.name}: {body}")
    if cur is not None:
        report.warn("file ends inside a CONTINGENCY block", key="unterminated", example=cur.name)
        close()
    return cons, autos, report


def _action_text(a: Action) -> str:
    if a.supported and a.value is None and a.unit is None:
        if a.element in ("branch", "transformer3"):
            return f"{a.verb} {_branch_text(BranchRef(a.buses, a.ident))}"
        if a.element == "unit" and len(a.buses) == 1:
            ident = "" if a.ident is None else f" {_id_text(a.ident)}"
            return f"{a.verb} MACHINE{ident} FROM BUS {_bus_text(a.buses[0])}"
        if a.element == "bus" and len(a.buses) == 1:
            return f"{a.verb} BUS {_bus_text(a.buses[0])}"
    if not a.text:
        raise ValueError(f"cannot write a {a.verb} {a.element} action without its source text")
    return a.text


def write_con(contingencies: list[Contingency], automatic: list[AutoSpec] = ()) -> str:
    lines = []
    for spec in automatic:
        if spec.kind == "skip":
            lines += ["SKIP", *(f"  {_skip_text(b)}" for b in spec.branches), "END"]
        elif spec.kind in _AUTO_TEXT and spec.selector is not None:
            lines.append(f"{_AUTO_TEXT[spec.kind]} {_sel_text(spec.selector)}")
        elif spec.text:
            lines.append(spec.text)
        else:
            raise ValueError(f"cannot write automatic spec {spec.kind!r} without its source text")
    for c in contingencies:
        lines.append(f"CONTINGENCY {_q(c.name)}" if c.name else "CONTINGENCY")
        lines += [f"  {_action_text(a)}" for a in c.actions]
        lines.append("END")
    lines.append("END")
    return "\n".join(lines) + "\n"


# ---- text helpers -----------------------------------------------------------------------------------
def _fmt(x: float) -> str:
    x = float(x)
    return str(int(x)) if x.is_integer() and abs(x) < 1e15 else repr(x)


def _q(s: str) -> str:
    return f'"{s}"' if "'" in s else f"'{s}'"


def _bus_text(b: BusRef) -> str:
    return str(b) if isinstance(b, int) else _q(b)


def _id_text(c: str) -> str:
    bare = re.fullmatch(r"[A-Za-z0-9&]+", c) and c.upper() not in _STOP | _UNITS | set(_ELEMENT)
    return c if bare else _q(c)


def _kv_text(kv: tuple[float, float] | None) -> str:
    if kv is None:
        return ""
    return f" KV {_fmt(kv[0])}" if kv[0] == kv[1] else f" KVRANGE {_fmt(kv[0])} {_fmt(kv[1])}"


def _sel_text(sel: Selector) -> str:
    base = {"subsystem": lambda v: f"SUBSYSTEM {_q(v)}", "bus": lambda v: f"BUS {_bus_text(v)}",
            "all": lambda v: "ALL BUSES"}.get(sel.kind, lambda v: f"{sel.kind.upper()} {v}")(sel.value)
    return base + _kv_text(sel.kv)


def _branch_text(b: BranchRef) -> str:
    buses = " TO ".join(f"BUS {_bus_text(x)}" for x in b.buses)
    ckt = "" if b.ckt is None else f" CKT {_id_text(b.ckt)}"
    return f"BRANCH FROM {buses}{ckt}"


# ---- resolution -------------------------------------------------------------------------------------
def _norm_id(c) -> str:
    s = str(c).strip().strip("'\"").strip().upper()
    return s.lstrip("0") or ("0" if s else "")


def _pick(items: list, ident: str | None, get):
    """The item whose id matches `ident`; an omitted id means '1', or the only item."""
    if not items:
        return None
    want = "1" if ident is None else _norm_id(ident)
    hit = [x for x in items if _norm_id(get(x)) == want]
    if hit:
        return hit[0]
    return items[0] if ident is None and len(items) == 1 else None


@dataclass
class _Unit:
    """One outage element: a branch row, or every leg/section of a 3-winding transformer/multi-section line."""

    rows: tuple[int, ...]
    terminals: tuple[int, ...]  # bus numbers
    label: str
    on: bool


class _Index:
    def __init__(self, case: Case, report: ImportReport):
        self.case, self.report = case, report
        f = case.branch[:, F_BUS].astype(int)
        t = case.branch[:, T_BUS].astype(int)
        self.pairs: dict[tuple[int, int], list[int]] = defaultdict(list)
        for k, (a, b) in enumerate(zip(f, t)):
            self.pairs[(min(a, b), max(a, b))].append(k)
        psse = case.meta.get("psse") or {}
        self.alias = {int(a): int(b) for a, b in psse.get("bus_alias") or []}
        self.x3 = [e for e in psse.get("xfmr3") or [] if self._valid(e, ("i", "j", "k"), "legs")]
        self.ms = [e for e in psse.get("multisection") or [] if self._valid(e, ("i", "j"), "branches")]
        moved = psse.get("file_ends") or {}
        self.file_ends: dict[int, tuple[int, int]] = {}  # a moved row -> its (FROM, TO) buses as the file gives them
        for k, i, j in moved.get("branch") or []:
            a, b = self.alias.get(int(i), int(i)), self.alias.get(int(j), int(j))
            rows = self.pairs[(min(a, b), max(a, b))]
            if 0 <= int(k) < case.nl and int(k) not in rows:
                rows.append(int(k))
            if 0 <= int(k) < case.nl:
                self.file_ends[int(k)] = (a, b)
        self.split: dict[int, list[int]] = defaultdict(list)  # a bus -> the buses split off it
        for e in psse.get("split_buses") or []:
            if int(e["num"]) in case._index:
                self.split[self.alias.get(int(e["split_from"]), int(e["split_from"]))].append(int(e["num"]))
        ids = case.meta.get("gen_ids")
        if ids is None or len(ids) != case.ng:
            seen: dict[int, int] = defaultdict(int)
            ids = []
            for b in case.gen[:, GEN_BUS].astype(int):
                seen[b] += 1
                ids.append(str(seen[b]))
        self.gen_ids = [str(x) for x in ids]
        self.gens_at: dict[int, list[int]] = defaultdict(list)
        for g, b in enumerate(case.gen[:, GEN_BUS].astype(int)):
            self.gens_at[b].append(g)
        for g, b in moved.get("gen") or []:
            at = self.gens_at[self.alias.get(int(b), int(b))]
            if 0 <= int(g) < case.ng and int(g) not in at:
                at.append(int(g))
        self._names: dict[str, list[int]] | None = None
        self._units: list[_Unit] | None = None

    def _valid(self, e: dict, terminals, rows_key) -> bool:
        try:
            ok = all(int(e[x]) in self.case._index for x in terminals) and \
                all(0 <= int(r) < self.case.nl for r in e[rows_key])
        except (KeyError, TypeError, ValueError):
            ok = False
        if not ok:
            self.report.warn("malformed three-winding/multi-section entry in case.meta['psse'] ignored",
                             key="bad-meta", example=str(e)[:120])
        return ok

    # bus, branch and generator lookups
    def family(self, n: int) -> list[int]:
        """Bus `n` and the buses open switching devices split off it."""
        return [n, *self.split.get(n, [])]

    def home_ids(self) -> np.ndarray:
        """Bus numbers with each split-off bus numbered as the bus it was split from."""
        ids = self.case.bus_ids.copy()
        for n, parts in self.split.items():
            for p in parts:
                ids[self.case.bus_index(p)] = n
        return ids

    def bus(self, ref: BusRef) -> int | None:
        if isinstance(ref, (int, np.integer)):
            n = self.alias.get(int(ref), int(ref))
            return n if n in self.case._index else None
        if self._names is None:
            self._names = defaultdict(list)
            for r, name in enumerate(self.case.bus_names):
                self._names[str(name).strip().upper()].append(r)
        s = " ".join(str(ref).upper().split())
        kv = self.case.bus[:, BASE_KV]
        m = re.fullmatch(r"(.*\S)\s+([0-9]*\.?[0-9]+)", s)
        if m:
            want = float(m.group(2))
            rows = [r for r in self._names.get(m.group(1), []) if abs(kv[r] - want) <= 0.01 + 0.005 * want]
            if len(rows) == 1:
                return int(self.case.bus_ids[rows[0]])
        rows = self._names.get(s, [])
        if len(rows) == 1:
            return int(self.case.bus_ids[rows[0]])
        if len(rows) > 1:
            self.report.warn("bus name matches several buses; give the base kV or the number",
                             key="ambiguous-bus", example=str(ref))
        return None

    def _x3_ends(self, e: dict) -> list[set]:
        """A three-winding transformer's buses, and its file buses when node-breaker data moved one."""
        return [{int(e["i"]), int(e["j"]), int(e["k"])}, {self.alias.get(int(x), int(x)) for x in e.get("file", ())}]

    def branch(self, buses: tuple, ckt: str | None) -> list[int] | None:
        nums = [self.bus(b) for b in buses]
        if None in nums:
            return None
        if len(nums) == 3:
            e = _pick([e for e in self.x3 if set(nums) in self._x3_ends(e)], ckt, lambda e: e.get("ckt", "1"))
            return [int(r) for r in e["legs"]] if e else None
        if len(nums) != 2:
            return None
        a, b = nums
        ms = [e for e in self.ms if {int(e["i"]), int(e["j"])} == {a, b}]
        pairs = self.pairs.get((min(a, b), max(a, b)), [])
        # An omitted id is '1', as an explicit CKT 1 reads: the ordinary circuit 1 before any multi-section line (whose
        # ids start with '&'); only when nothing answers to '1' is a lone element between the buses taken.
        want = "1" if ckt is None else ckt
        e = _pick(ms, want, lambda e: e.get("id", "1")) if ckt is not None else None
        if e:
            return [int(r) for r in e["branches"]]
        k = _pick(pairs, want, lambda k: self.case.branch_ckt[k])
        if k is not None:
            if ckt is None and ms:
                self.report.warn("a branch named without a circuit id is taken as circuit 1, not the multi-section "
                                 "line between the same buses", key="no-ckt-multisection",
                                 example=f"{a}-{b}: circuit 1, not {', '.join(str(m.get('id')) for m in ms)}")
            return [k]
        # Tolerance: a multi-section line named without its '&'.
        e = _pick(ms, str(want).lstrip("&"), lambda e: str(e.get("id", "1")).lstrip("&"))
        if e:
            return [int(r) for r in e["branches"]]
        if ckt is None and len(ms) + len(pairs) == 1:  # the only element between the buses, whatever its id
            return [int(r) for r in ms[0]["branches"]] if ms else [pairs[0]]
        return None

    def gen(self, bus: BusRef, ident: str | None) -> int | None:
        n = self.bus(bus)
        return None if n is None else _pick(self.gens_at.get(n, []), ident, lambda g: self.gen_ids[g])

    def units(self) -> list[_Unit]:
        if self._units is None:
            br, ckt = self.case.branch, self.case.branch_ckt
            claimed: set[int] = set()
            out = []
            for e in self.x3:
                rows = tuple(int(r) for r in e["legs"])
                i, j, k = int(e["i"]), int(e["j"]), int(e["k"])
                out.append(_Unit(rows, (i, j, k), f"{i}-{j}-{k}({e.get('ckt', '1')})",
                                 bool(np.any(br[list(rows), BR_STATUS] > 0))))
                claimed.update(rows)
            for e in self.ms:
                rows = tuple(int(r) for r in e["branches"])
                i, j = int(e["i"]), int(e["j"])
                out.append(_Unit(rows, (i, j), f"{i}-{j}({e.get('id', '&1')})",
                                 bool(np.any(br[list(rows), BR_STATUS] > 0))))
                claimed.update(rows)
            for r in range(self.case.nl):
                if r not in claimed:
                    f, t = int(br[r, F_BUS]), int(br[r, T_BUS])
                    out.append(_Unit((r,), (f, t), f"{f}-{t}({ckt[r]})", bool(br[r, BR_STATUS] > 0)))
            out.sort(key=lambda u: min(u.rows))
            self._units = out
        return self._units

    def inside(self, u: _Unit, mask: np.ndarray) -> bool:
        return all(mask[self.case.bus_index(b)] for b in u.terminals)

    def tie(self, u: _Unit, mask: np.ndarray) -> bool:
        flags = [bool(mask[self.case.bus_index(b)]) for b in u.terminals]
        return any(flags) and not all(flags)


def _find_sub(name: str, subsystems) -> Subsystem | None:
    key = name.strip().upper()
    return next((s for s in subsystems or () if s.name.strip().upper() == key), None)


def _kv_mask(case: Case, lo: float, hi: float) -> np.ndarray:
    kv = case.bus[:, BASE_KV]
    tol = 0.01 + 0.001 * hi
    return (kv >= lo - tol) & (kv <= hi + tol)


def _owner_mask(case: Case, owners: set[int], report: ImportReport | None) -> np.ndarray:
    own = case.meta.get("bus_owner")
    if own is None or len(own) != case.nb:
        if report is not None:
            report.warn("OWNER selection needs case.meta['bus_owner']; none selected", key="no-owner")
        return np.zeros(case.nb, dtype=bool)
    return np.isin(np.asarray(own, dtype=float).astype(int), list(owners))


def _criteria(case: Case, s: Subsystem, idx: _Index | None, report: ImportReport | None) -> list[np.ndarray]:
    """One mask per record kind present in `s`."""
    out = []
    ids = idx.home_ids() if idx is not None else case.bus_ids
    if s.buses or s.bus_ranges:
        m = np.zeros(case.nb, dtype=bool)
        for b in s.buses:
            n = idx.bus(b) if idx is not None else (b if b in case._index else None)
            if n is None:
                if report is not None:
                    report.warn("subsystem names a bus not in the case", key="sub-unknown-bus",
                                example=f"{s.name}: {b}")
            else:
                for p in idx.family(n) if idx is not None else [n]:
                    m[case.bus_index(p)] = True
        for a, b in s.bus_ranges:
            m |= (ids >= a) & (ids <= b)
        out.append(m)
    if s.areas:
        out.append(np.isin(case.bus[:, BUS_AREA].astype(int), list(s.areas)))
    if s.zones:
        out.append(np.isin(case.bus[:, ZONE].astype(int), list(s.zones)))
    if s.owners:
        out.append(_owner_mask(case, s.owners, report))
    if s.kv_ranges:
        m = np.zeros(case.nb, dtype=bool)
        for lo, hi in s.kv_ranges:
            m |= _kv_mask(case, lo, hi)
        out.append(m)
    return out


def resolve_subsystem(case: Case, sub: Subsystem | str, subsystems=(), report: ImportReport | None = None,
                      _idx: _Index | None = None) -> np.ndarray:
    """Bus mask of a subsystem (or of the subsystem named `sub` in `subsystems`)."""
    if isinstance(sub, str):
        found = _find_sub(sub, subsystems)
        if found is None:
            if report is not None:
                report.warn("unknown subsystem; it selects no buses", key="unknown-sub", example=sub)
            return np.zeros(case.nb, dtype=bool)
        sub = found
    idx = _idx or _Index(case, report or ImportReport(format="psse-sub"))
    mask = np.zeros(case.nb, dtype=bool)
    for m in _criteria(case, sub, idx, report):
        mask |= m
    for j in sub.joins:
        parts = _criteria(case, j, idx, report)
        if parts:
            mask |= np.logical_and.reduce(parts) & ~_skipped(case, j, idx, report)
    return mask & ~_skipped(case, sub, idx, report)


def _skipped(case: Case, s: Subsystem, idx: _Index, report: ImportReport | None) -> np.ndarray:
    """The buses `SKIP` lines leave out of `s` (with the parts open switching devices split off them)."""
    m = np.zeros(case.nb, dtype=bool)
    for b in s.skipped:
        n = idx.bus(b)
        if n is None:
            if report is not None:
                report.warn("SKIP names a bus not in the case", key="sub-unknown-bus", example=f"{s.name}: {b}")
            continue
        for p in idx.family(n):
            m[case.bus_index(p)] = True
    return m


def _selector_mask(case: Case, sel: Selector, subsystems, report: ImportReport, idx: _Index) -> np.ndarray:
    if sel.kind == "subsystem":
        m = resolve_subsystem(case, str(sel.value), subsystems, report, idx)
    elif sel.kind in ("area", "zone"):
        m = case.bus[:, BUS_AREA if sel.kind == "area" else ZONE].astype(int) == int(sel.value)
    elif sel.kind == "owner":
        m = _owner_mask(case, {int(sel.value)}, report)
    elif sel.kind == "bus":
        m = np.zeros(case.nb, dtype=bool)
        n = idx.bus(sel.value)
        if n is None:
            report.warn("names a bus not in the case", key="unknown-bus", example=str(sel.value))
        else:
            for p in idx.family(n):
                m[case.bus_index(p)] = True
    else:
        m = np.ones(case.nb, dtype=bool)
    if sel.kv is not None:
        m = m & _kv_mask(case, *sel.kv)
    return m


def resolve_contingencies(case: Case, contingencies: list[Contingency], auto_specs: list[AutoSpec] = (),
                          subsystems=(), report: ImportReport | None = None,
                          _idx: _Index | None = None) -> list[ResolvedContingency]:
    report = report or ImportReport(format="psse-con")
    idx = _idx or _Index(case, report)
    out: list[ResolvedContingency] = []

    for n, c in enumerate(contingencies, 1):
        name = c.name or f"CONTINGENCY {n}"
        branches: list[int] = []
        gens: list[int] = []
        other: list[str] = []
        for a in c.actions:
            text = a.text or _action_text(a)
            if not a.supported:
                other.append(text)
            elif a.element in ("branch", "transformer3"):
                rows = idx.branch(a.buses, a.ident)
                if rows is None:
                    report.warn("contingency names a branch not in the case", key="unknown-branch",
                                example=f"{name}: {text}")
                else:
                    branches += rows
            elif a.element == "unit":
                g = idx.gen(a.buses[0], a.ident) if len(a.buses) == 1 else None
                if g is None:
                    report.warn("contingency names a generator not in the case", key="unknown-gen",
                                example=f"{name}: {text}")
                else:
                    gens.append(g)
            else:  # bus: open everything connected to it
                b = idx.bus(a.buses[0]) if len(a.buses) == 1 else None
                if b is None:
                    report.warn("contingency names a bus not in the case", key="unknown-bus",
                                example=f"{name}: {text}")
                    continue
                br = case.branch
                parts = idx.family(b)
                branches += np.flatnonzero(np.isin(br[:, F_BUS], parts) | np.isin(br[:, T_BUS], parts)).tolist()
                for p in parts:
                    gens += idx.gens_at.get(p, [])
                if any(np.any(case.bus[case.bus_index(p), [PD, QD, GS, BS]] != 0) for p in parts):
                    other.append(f"{text}: its load and shunts stay connected (only branches and units open)")
        branches, gens = list(dict.fromkeys(branches)), list(dict.fromkeys(gens))
        if not branches and not gens:
            report.skip("contingency", "nothing in it resolved to a branch or generator of the case", example=name)
            continue
        out.append(ResolvedContingency(name, branches, gens, other, "explicit"))

    skipped: set[int] = set()  # SKIP blocks: branch rows no automatic spec takes out
    for spec in auto_specs:
        for ref in spec.branches if spec.kind == "skip" else ():
            rows = idx.branch(ref.buses, ref.ckt)
            if rows is None:
                report.warn("SKIP names a branch not in the case", key="unknown-branch", example=_skip_text(ref))
            else:
                skipped.update(rows)
    seen: set = set()

    def emit(name: str, branches, gens, source: str) -> None:
        key = (tuple(sorted(branches)), tuple(sorted(gens)))
        if key in seen:
            report.count("duplicate automatic contingencies skipped")
            return
        seen.add(key)
        out.append(ResolvedContingency(name, list(branches), list(gens), [], source))

    for spec in auto_specs:
        if spec.kind == "skip":
            continue
        source = spec.text or (f"{_AUTO_TEXT[spec.kind]} {_sel_text(spec.selector)}" if spec.selector else spec.kind)
        if spec.kind not in _AUTO_TEXT or spec.selector is None:
            report.skip("automatic contingency spec", "form not supported", example=source)
            continue
        mask = _selector_mask(case, spec.selector, subsystems, report, idx)
        before = len(out)
        if spec.kind == "single_unit":
            on = case.gen[:, GEN_STATUS] > 0
            for g in np.flatnonzero(on & mask[case.gen_bus]):
                emit(f"SINGLE UNIT {int(case.gen[g, GEN_BUS])}({idx.gen_ids[g]})", [], [int(g)], source)
        else:
            test = idx.tie if spec.kind == "single_tie" else idx.inside
            units = [u for u in idx.units() if u.on and test(u, mask) and skipped.isdisjoint(u.rows)]
            if spec.kind == "single_branch":
                for u in units:
                    emit(f"SINGLE BRANCH {u.label}", u.rows, [], source)
            elif spec.kind == "single_tie":
                for u in units:
                    emit(f"SINGLE TIE {u.label}", u.rows, [], source)
            elif spec.kind == "double_branch":
                total = len(units) * (len(units) - 1) // 2
                if total > DOUBLE_CAP:
                    report.warn(f"DOUBLE BRANCH would make {total} contingencies; only the first {DOUBLE_CAP} kept",
                                key="double-cap", example=source)
                for u, v in itertools.islice(itertools.combinations(units, 2), DOUBLE_CAP):
                    emit(f"DOUBLE BRANCH {u.label} + {v.label}", u.rows + v.rows, [], source)
            else:  # parallel_branch: two-terminal elements sharing both terminals
                groups: dict[frozenset, list[_Unit]] = defaultdict(list)
                for u in units:
                    if len(u.terminals) == 2:
                        groups[frozenset(u.terminals)].append(u)
                for g in groups.values():
                    if len(g) > 1:
                        a, b = sorted(g[0].terminals)
                        emit(f"PARALLEL {a}-{b}", tuple(r for u in g for r in u.rows), [], source)
        if len(out) == before:
            report.warn("automatic spec produced no contingencies", key="auto-empty", example=source)
    report.count("resolved contingencies", len(out))
    return out


def resolve_monitor(case: Case, spec: MonitorSpec, subsystems=(), report: ImportReport | None = None,
                    _idx: _Index | None = None) -> ResolvedMonitor:
    report = report or ImportReport(format="psse-mon")
    idx = _idx or _Index(case, report)
    branches = np.zeros(case.nl, dtype=bool)
    for sel in spec.branch_sets:
        mask = _selector_mask(case, sel, subsystems, report, idx)
        for u in idx.units():
            if idx.inside(u, mask):
                branches[list(u.rows)] = True
    for sel in spec.tie_sets:
        mask = _selector_mask(case, sel, subsystems, report, idx)
        for u in idx.units():
            if idx.tie(u, mask):
                branches[list(u.rows)] = True
    for ref in spec.branches:
        rows = idx.branch(ref.buses, ref.ckt)
        if rows is None:
            report.warn("monitor names a branch not in the case", key="unknown-branch",
                        example=_branch_text(ref))
        else:
            branches[rows] = True
    if not (spec.branch_sets or spec.tie_sets or spec.branches):
        branches = case.branch[:, RATE_A] > 0
        report.notes.append("no branch monitors in the file: every rated branch is monitored")
    elif not branches.any():  # an unknown subsystem (its .sub left out), say: never monitor nothing
        branches = case.branch[:, RATE_A] > 0
        report.warn(f"the branch monitors select no branch of the case: every rated branch "
                    f"({int(branches.sum())}) is monitored instead", key="mon-empty-branches")
    for ref in spec.skipped:
        rows = idx.branch(ref.buses, ref.ckt)
        if rows is None:
            report.warn("SKIP names a branch not in the case", key="unknown-branch", example=_skip_text(ref))
        else:
            branches[rows] = False

    vmin, vmax = case.bus[:, VMIN].copy(), case.bus[:, VMAX].copy()
    buses = np.zeros(case.nb, dtype=bool) if spec.voltage_ranges else np.ones(case.nb, dtype=bool)
    for vm in spec.voltage_ranges:  # later lines win where they overlap
        m = _selector_mask(case, vm.selector, subsystems, report, idx)
        buses |= m
        vmin[m], vmax[m] = vm.low, vm.high
    emergency = [vm for vm in spec.voltage_ranges if vm.emergency]
    if emergency:  # kept for the round trip (write_mon), checked by nothing: conservative, but the user should know
        report.warn("emergency voltage ranges (a range's second pair) are read but not applied: N-1 judges "
                    "post-contingency voltages against the normal range", key="mon-emergency-unapplied",
                    example=f"{_sel_text(emergency[0].selector)}: normal {_fmt(emergency[0].low)}-"
                            f"{_fmt(emergency[0].high)}, emergency {_fmt(emergency[0].emergency[0])}-"
                            f"{_fmt(emergency[0].emergency[1])}")
    if spec.voltage_ranges and not buses.any():
        buses[:] = True
        report.warn("the voltage-range monitors select no bus of the case: every bus is monitored at its own limits "
                    "instead", key="mon-empty-buses")
    dv_drop, dv_rise = np.full(case.nb, np.nan), np.full(case.nb, np.nan)
    if spec.voltage_deviations:
        report.warn("voltage-deviation monitors are read but not checked: N-1 counts voltage ranges only",
                    key="dv-unchecked")
    for vm in spec.voltage_deviations:
        m = _selector_mask(case, vm.selector, subsystems, report, idx)
        dv_drop[m] = vm.low
        dv_rise[m] = np.nan if vm.high is None else vm.high

    def ends(r: int) -> tuple[int, int]:
        """A row's (FROM, TO) buses as the file gives them: a row whose end an open switching device moved to a split
        bus is matched, and signed, by the file's own ends (its F_BUS is the split bus now, its FROM end still the
        file's FROM bus)."""
        return idx.file_ends.get(r, (int(case.branch[r, F_BUS]), int(case.branch[r, T_BUS])))

    interfaces = []
    for itf in spec.interfaces:
        rows, weights, missing = [], [], []
        for mem in itf.members:
            found = idx.branch(mem.branch.buses, mem.branch.ckt)
            start = idx.bus(mem.branch.buses[0]) if found else None
            if not found or start is None:
                report.warn("interface member not in the case: the interface is summed over the rest",
                            key="unknown-itf-member", example=f"{itf.name}: {_branch_text(mem.branch)}")
                missing.append(_branch_text(mem.branch))
                continue
            # One row carries the member's flow: the leg/section at the listed FROM bus (`ends`).
            row = next((r for r in found if start in ends(r)), found[0])
            sign = 1.0 if ends(row)[0] == start else -1.0
            rows.append(row)
            weights.append(sign * mem.weight)
        if not rows:
            report.skip("interface", "no member resolved to a branch of the case", example=itf.name)
            continue
        interfaces.append({"name": itf.name, "branches": rows, "weights": weights, "rating": itf.rating,
                           "missing": missing})
    report.count("monitored branches", int(branches.sum()))
    report.count("monitored buses", int(buses.sum()))
    report.count("resolved interfaces", len(interfaces))
    return ResolvedMonitor(branches, buses, vmin, vmax, dv_drop, dv_rise, interfaces)


def _fold(into: ImportReport, other: ImportReport) -> None:
    """`ImportReport.merge` plus the warning examples it does not carry over."""
    into.merge(other)
    for w in other.warnings:
        for x in into.warnings:
            if x["key"] == f"{other.format}:{w['key']}":
                x["examples"] = (x["examples"] + [e for e in w["examples"] if e not in x["examples"]])[:EXAMPLES]


def load_aux(case: Case, con_text: str | None = None, mon_text: str | None = None,
             sub_text: str | None = None) -> dict:
    """Parse and resolve whichever of the three files are given; one combined report."""
    reports: list[ImportReport] = []
    subs: list[Subsystem] = []
    sub_out = []
    if sub_text is not None:
        subs, rep = read_sub(sub_text)
        idx = _Index(case, rep)
        for s in subs:
            mask = resolve_subsystem(case, s, subs, rep, idx)
            sub_out.append({"name": s.name, "definition": s, "buses": case.bus_ids[mask].tolist()})
        reports.append(rep)
    monitor = None
    if mon_text is not None:
        spec, rep = read_mon(mon_text)
        monitor = resolve_monitor(case, spec, subs, rep)
        reports.append(rep)
    resolved: list[ResolvedContingency] = []
    if con_text is not None:
        cons, autos, rep = read_con(con_text)
        resolved = resolve_contingencies(case, cons, autos, subs, rep)
        reports.append(rep)
    report = ImportReport(format=reports[-1].format if reports else "psse-con")
    for rep in reports:
        _fold(report, rep)
    return {"contingencies": resolved, "monitor": monitor, "subsystems": sub_out, "report": report}
