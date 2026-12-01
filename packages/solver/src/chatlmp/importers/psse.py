"""PSS/E RAW reader (revisions 29-35) producing a Chat LMP `Case` and an `ImportReport`.

Reading
-------
The first record carries IC, SBASE, REV, XFRRAT, NXFRAT, BASFRQ; records 2-3 are free-text titles. Lines starting
with ``@!`` are column-header comments (v34+). PSS/E reads records by position, so the headers only tell apart the
layouts one revision has had: PSS/E 34.8 writes a unit's NREG and a winding's NOD last, where v35 puts them after
IREG and CONT (without headers a v34 record is read by its field count: a unit of 30 fields or more, or a winding
line of 27 or more, takes v35's positions). Fields are separated by commas or blanks, strings are single- or
double-quoted (PowerWorld writes names such as ``'O'Donnell 115'`` with an unescaped apostrophe: a quote only closes
a string when a separator follows it; a doubled quote, ``'1'' DROP'``, is one quote inside the string, PSS/E's
escape), ``/`` starts a comment outside quotes, a lone ``0`` ends a section (also
inside a GNE record, which can end that section early; GNE devices are skipped anyway) and ``Q`` ends the file.
Sections are taken in the order PSS/E defines for the revision; the ``END OF X DATA, BEGIN Y DATA`` comments, when
present, name the next section and win over the order (with a warning if they disagree). A v34+ file may open with
SYSTEM-WIDE DATA (GENERAL/GAUSS/.../RATING lines); its THRSHZ is kept and used as the zero-impedance threshold.

Conversion conventions (all quantities end up MATPOWER-style: MW, Mvar, p.u. on SBASE)
------------------------------------------------------------------------------------------
* Loads: PL/QL constant power; IP/IQ constant current are converted to constant power at 1 p.u. (warning);
  YP/YQ constant admittance go to the bus shunt exactly at 1 p.u. (GS += YP, BS += YQ: PSS/E's YQ is
  positive for a capacitive load). v34+ distributed generation (DGENP/DGENQ with the mode flag on) is netted
  out of the load. Out-of-service loads are dropped. `meta["psse"]["loads"]` keeps every load's terms.
* Shunts: v29-30 bus GL/BL, fixed shunts, and switched shunts at BINIT all go to the bus shunt (a switched shunt's
  entry in `meta["psse"]["shunts"]` keeps its control fields: MODSW, ADJM, VSWHI/VSWLO, SWREM, NREG, RMPCT, RMIDNT,
  blocks). Line shunts GI/BI/GJ/BJ go to the terminal buses of in-service branches; transformer magnetizing
  admittance (CM=1 on system base; CM=2 no-load loss in W and exciting current on the winding base) goes to the
  winding-1 bus of an in-service transformer. Both are listed in `meta["psse"]["branch_shunts"]`; a contingency or
  edit that opens the branch later leaves them on the bus. (PSS/E's three-winding model may hang the magnetizing
  branch at the star point instead; the difference is second order.)
* Two-winding transformers follow PSS/E's model bus I -[t1:1]- Z -[1:t2]- bus J, which in MATPOWER form is TAP =
  t1/t2, SHIFT = ANG1 and Z_branch = Z * t2^2 (PSS/E Program Application Guide eq. 4.21b; PowerModels does the same;
  MATPOWER's psse2mpc omits the t2^2 factor, which matters only when WINDV2 != 1). t1, t2 are the winding ratios in
  p.u. of the bus base kV: CW=1 WINDV; CW=2 WINDV/BASKV; CW=3 WINDV*NOMV/BASKV (NOMV=0 means the bus base kV; a
  blank WINDV is 1.0, or BASKV for CW=2). CZ=1 takes R/X as given on the system base even when NOMV differs from the
  bus base kV (as MATPOWER, PowerModels and PowerWorld's own export of the PowerModels frankenstein_00 case do);
  CZ=2 converts from SBASE1-2 and NOMV1; CZ=3 takes the load loss in W and |Z|. STAT 2/4 (a winding out) take a
  two-winding transformer out of service.
* Impedance correction tables: the factor is interpolated linearly at the winding's phase-shift angle when
  |CODn| = 3, otherwise at its ratio (p.u. of the nominal winding voltage); outside the table the end value is
  used. v34+ tables are I followed by (T, Re(F), Im(F)) triplets over as many lines as the table needs, closed by
  a 0, 0, 0 triplet (PSS/E writes it after the last point, on the same line); v29-33 tables are (T, F) pairs on
  one line. Complex factors multiply R + jX as a complex number. Applied factors are in
  `meta["psse"]["impedance_correction"]`.
* Three-winding transformers: a star bus numbered from 10^ceil(log10(max bus + 1)) + 1 (the MATPOWER and
  PowerModels numbering), base kV 1.0, voltage VMSTAR/ANSTAR, area/zone of winding 1. Z12/Z23/Z31 are brought
  to the system base (winding n's MVA base and NOMVn for CZ=2/3) and split into star legs
  Z1 = (Z12+Z31-Z23)/2 etc. Each leg runs from its winding bus to the star with that winding's ratio, angle
  and ratings. STAT 0/2/3/4 take out all/winding 2/winding 3/winding 1.
* Generators: PG, QG, QMAX=QT, QMIN=QB, VG=VS, MBASE, PMAX=PT, PMIN=PB; out-of-service units are kept with
  status 0. Remote regulation (IREG) is modelled as local, with a warning. WMOD and WPF are not read: every unit
  holds VS within QT/QB.
* Ratings are compared with MVA flows; XFRRAT/NXFRAT are not applied (with NXFRAT = 1 PSS/E reads ratings as
  current at 1 p.u. voltage, so its loading is higher by 1/|V|).
* Isolated buses (IDE=4) are kept as type NONE; their branches (with their line shunts and magnetizing admittance)
  and generators are taken out of service.
* Branches with R = X = 0 get X = THRSHZ (default 1e-4, or GENERAL's THRSHZ). PSS/E treats a branch with R = 0 and
  |X| <= THRSHZ as a zero-impedance line; a nonzero X below the threshold is kept as given here.
* Multi-section lines keep every section as its own branch between the dummy buses; the grouping is in
  `meta["psse"]["multisection"]` (so ``&1``-style ids in contingency files resolve to branch rows).
* Voltage controls go to `meta["controls"]` (docs/voltage-controls.md): every winding with COD 1 (its controlled
  bus CONT, band VMI-VMA, tap range RMA/RMI in TAP units of its branch, NTP positions) and every switched shunt with
  MODSW 1 or 2 (band VSWLO-VSWHI, controlled bus SWREM, the admittances its blocks can make under ADJM). Other
  control modes are warnings and a negative COD is a note; those devices keep the file's positions.
* DC links and FACTS devices become fixed P/Q injections (one warning per device; `meta["psse"]["injections"]`
  lists them): a two-terminal DC line puts its rectifier power on the rectifier bus as load and its inverter
  power (rectifier power less RDC*I^2) on the inverter bus as negative load; converter reactive consumption is
  not modelled. A VSC line puts DCSET of the power-controlling converter at its bus and the opposite at the
  other (lossless), unless a converter is out of service (TYPE 0); converter voltage/power-factor control is not
  modelled. A FACTS series device in MODE 1
  moves PDES/QDES from its sending to its terminal bus; shunt-only and other modes are skipped. Multi-terminal
  DC, GNE devices and induction machines are skipped.
* Node-breaker data (v34/v35 SUBSTATION DATA: substation, node, switching-device and terminal records) sets the
  buses, as PowSyBl's and VeraGrid's readers do (the PSS/E manual is not public): the in-service nodes (STATUS other
  than 0) joined by closed switching devices form the parts of the network, and a terminal record puts an equipment
  end on its node's part: loads, units, shunts, branches, transformers, and two-terminal DC, VSC and FACTS devices
  (found by name). Induction-machine and multi-terminal DC terminals are ignored, as those devices are skipped. Each
  BUS DATA bus keeps one of the parts holding its in-service nodes: the one with most of its own in-service
  equipment (by terminal record), then most of its nodes, then the first in file order; its equipment without a
  terminal record stays there. Buses that keep one part merge (union-find; the representative is the swing, then PV,
  then lowest number; a different base kV or unit voltage setpoint is a warning), and branches left with both ends
  on one bus are dropped. A part no bus kept, which open devices cut off, becomes a new bus (numbered after the
  file's buses, named "<bus name> / <first node name>") when branches still meet there; with no in-service branch,
  or with one branch and nothing else (a line whose breaker is open at that end), it is cut off. Equipment cut off,
  or on an out-of-service node, goes out of service (a three-winding transformer loses that winding; a DC, VSC or
  FACTS device is skipped), and a bus whose nodes are all out of service is isolated as with IDE=4. Equipment whose
  node is another bus's, or is closed onto a part another bus keeps, moves to that bus (warning). `meta["psse"]`:
  `substations` keeps each substation's number, name and coordinates (None when both are 0) and its nodes as [node,
  name, bus the node ends up on (None when out of service or cut off), status]; `bus_alias` lists [bus, bus it
  merged into]; `split_buses` the new buses ({num, split_from, substation, nodes}); `file_ends` the branch rows
  [row, I, J] and generator rows [row, I] whose buses differ from the file's beyond merges (a three-winding
  transformer's `xfmr3` entry gets `file`), so `.con`/`.mon`/`.sub` files resolve by the file's bus numbers.
* SYSTEM SWITCHING DEVICE DATA (bus-to-bus breakers): kept as branches (kind "line") with R=0 and
  X = max(X, THRSHZ), status from the record. PSS/E solves a closed device as a zero-impedance line; a branch at
  the threshold impedance reproduces that to within the threshold and keeps the device switchable. Rows are
  listed in `meta["psse"]["switches"]`.
"""
from __future__ import annotations

import contextvars
import math
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import pairwise
from pathlib import Path

import numpy as np

from ..model.case import (
    BRANCH_LINE,
    BRANCH_TRANSFORMER,
    NONE,
    PQ,
    PV,
    REF,
    Case,
)
from ..controls.devices import shunt_states
from .report import ImportReport

FORMAT = "psse-raw"
_COD = {1: "voltage", 2: "reactive power flow", 3: "active power flow (phase shift)", 4: "DC line quantity",
        5: "asymmetric active power flow"}
_MODSW = {1: "discrete voltage", 2: "continuous voltage", 3: "plant reactive power", 4: "VSC converter reactive power",
          5: "another shunt's admittance", 6: "FACTS shunt reactive power"}
MIN_REV, MAX_REV = 29, 35
_CUT = "cut off by open switching devices or an out-of-service node"
_ONE_BUS = "both ends on one bus once node-breaker data set the buses (merged, or a terminal on that bus's part)"
DEFAULT_THRSHZ = 1e-4

# ---- section names ---------------------------------------------------------------------------------------
SYSWIDE, BUS, LOAD, FSHUNT, GEN, BRANCH, SWITCH, XFMR = (
    "system-wide", "bus", "load", "fixed shunt", "generator", "branch", "system switching device", "transformer")
AREA, DC2, VSC, IMPCOR, MTDC, MSLINE, ZONE, IATRANS, OWNER, FACTS, SWSHUNT, GNE, INDMACH, SUBST = (
    "area", "two-terminal dc", "vsc dc", "impedance correction", "multi-terminal dc", "multi-section line",
    "zone", "inter-area transfer", "owner", "facts device", "switched shunt", "gne device", "induction machine",
    "substation")


def section_order(rev: int) -> list[str]:
    """Data sections after the case identification, in the order PSS/E writes them for `rev`."""
    if rev <= 30:
        return [BUS, LOAD, GEN, BRANCH, XFMR, AREA, DC2, VSC, SWSHUNT, IMPCOR, MTDC, MSLINE, ZONE, IATRANS,
                OWNER, FACTS]
    order = [BUS, LOAD, FSHUNT, GEN, BRANCH, XFMR, AREA, DC2, VSC, IMPCOR, MTDC, MSLINE, ZONE, IATRANS, OWNER,
             FACTS, SWSHUNT]
    if rev >= 32:
        order.append(GNE)
    if rev >= 33:
        order.append(INDMACH)
    if rev >= 34:
        order.insert(order.index(XFMR), SWITCH)
        order.append(SUBST)
    return order


# Comment text -> section, checked in this order (more specific names first).
_NAME_KEYS = [
    ("SYSTEM-WIDE", SYSWIDE), ("SYSTEM SWITCHING", SWITCH), ("SUBSTATION", SUBST), ("FIXED SHUNT", FSHUNT),
    ("SWITCHED SHUNT", SWSHUNT), ("IMPEDANCE CORRECTION", IMPCOR), ("TRANSFORMER", XFMR),
    ("MULTI-TERMINAL", MTDC), ("MULTI-SECTION", MSLINE), ("TWO-TERMINAL", DC2), ("VOLTAGE SOURCE", VSC),
    ("VSC", VSC), ("INTER-AREA", IATRANS), ("AREA", AREA), ("FACTS", FACTS), ("GNE", GNE),
    ("INDUCTION", INDMACH), ("ZONE", ZONE), ("OWNER", OWNER), ("GENERATOR", GEN), ("LOAD", LOAD),
    ("BRANCH", BRANCH), ("BUS", BUS),
]
_BEGIN = re.compile(r"BEGIN\s+(.*?)\s+DATA", re.IGNORECASE)
_SYSWIDE_KEYS = {"GENERAL", "GAUSS", "NEWTON", "ADJUST", "TYSL", "SOLVER", "RATING"}


def _section_name(text: str) -> str | None:
    up = text.upper()
    for key, sec in _NAME_KEYS:
        if key in up:
            return sec
    return None


# ---- tokenizer -------------------------------------------------------------------------------------------
class Quoted(str):
    """A token that was a quoted string in the file."""


_SEP = r"(?=[\s,/]|$)"
_TOKEN = re.compile(
    r"""\s*(?:(,)"""                                   # 1 field separator
    rf"""|'((?:[^']|''|'(?![\s,/]|$))*)'{_SEP}"""       # 2 single-quoted (a quote closes only before a separator;
    rf"""|"((?:[^"]|""|"(?![\s,/]|$))*)"{_SEP}"""       # 3 double-quoted   a doubled one is PSS/E's escaped quote)
    r"""|(/.*)"""                                      # 4 comment
    r"""|([^\s,/'"]+)"""                               # 5 bare token
    r"""|(['"].*))"""                                  # 6 unterminated quote: the rest of the line
)


def tokenize(line: str) -> tuple[list, str]:
    """Split one record line into fields and the trailing comment.

    Fields are `str` (bare), `Quoted` (quoted strings) or `None` (an empty field between two commas)."""
    out: list = []
    have = False  # the current field already has a value
    for m in _TOKEN.finditer(line):
        g = m.lastindex
        if g is None:
            continue
        if g == 1:
            if not have:
                out.append(None)
            have = False
        elif g == 4:
            return out, m.group(4)[1:].strip()
        elif g == 5:
            out.append(m.group(5))
            have = True
        elif g == 6:
            out.append(Quoted(m.group(6)[1:]))
            have = True
        else:  # a doubled quote inside is one quote: '1'' DROP' is the name 1' DROP
            q = "'" if g == 2 else '"'
            out.append(Quoted(m.group(g).replace(q + q, q)))
            have = True
    return out, ""


# (report, section, the record's lines) while a record is read: a field that does not read is reported against it
_AT: contextvars.ContextVar = contextvars.ContextVar("psse_record", default=None)


@contextmanager
def _reading(report: ImportReport, sec: str, lines):
    token = _AT.set((report, sec, tuple(lines)))
    try:
        yield
    finally:
        _AT.reset(token)


def _records(raw, sec: str, report: ImportReport):
    """The section's one-line records, each read with its place known (`_number` reports a field that does not read)."""
    for ln in raw.sections.get(sec, []):
        with _reading(report, sec, (ln,)):
            yield ln


def _number(tok, default, shown):
    """`tok` as a finite number; `default` when it is missing or empty, and also when it is not a finite number (a
    mistyped digit, `nan`, `inf`), which is then reported with its record, line and field, as read as `shown`."""
    if tok is None:
        return default
    s = str(tok).strip()
    if not s:
        return default
    try:
        v = float(s)
    except ValueError:
        try:
            v = float(s.upper().replace("D", "E"))
        except ValueError:
            v = None
    if v is not None and math.isfinite(v):
        return v
    at = _AT.get()
    if at is not None:
        report, sec, lines = at
        where = next((f"line {ln.no}, field {k + 1}" for ln in lines for k, x in enumerate(ln.toks) if x is tok), None)
        report.warn(f"{sec} data: a number field that does not read as a finite number is taken as its default",
                    f"raw-number:{sec}", f"{where or 'a field'}: {s!r} read as {shown!r}")
    return default


def _f(tok, default: float = 0.0) -> float:
    return _number(tok, default, default)


def _i(tok, default: int = 0) -> int:
    v = _number(tok, None, default)
    return default if v is None else round(v)


def _s(tok, default: str = "") -> str:
    return default if tok is None else str(tok).strip()


def _get(toks: list, k: int, default=None):
    return toks[k] if k < len(toks) and toks[k] is not None else default


# ---- lines and sections ----------------------------------------------------------------------------------
@dataclass
class Line:
    no: int  # 1-based line number in the file
    toks: list
    comment: str = ""


@dataclass
class RawFile:
    """The RAW file split into sections of tokenized lines (records are grouped per section later)."""

    rev: int
    ic: int
    sbase: float
    basfrq: float
    titles: list[str]
    system_wide: dict = field(default_factory=dict)
    sections: dict[str, list[Line]] = field(default_factory=dict)
    headers: dict[str, list[str]] = field(default_factory=dict)  # "@!" column-header comments per section
    substations: list[dict] = field(default_factory=list)


_REV_COMMENT = re.compile(r"PSS(?:/|\(tm\)|\(r\)|®)?\s*E[-\s]*(\d+)", re.IGNORECASE)


def decode(data: bytes) -> str:
    """Text of a PSS/E file (RAW, .con, .mon, .sub): UTF-8 without the byte-order mark Windows editors put first,
    else latin-1."""
    data = data.removeprefix(b"\xef\xbb\xbf")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def _decode(source) -> tuple[str, str | None]:
    if isinstance(source, bytes):
        return decode(source), None
    if isinstance(source, Path) or (isinstance(source, str) and "\n" not in source and Path(source).is_file()):
        return decode(Path(source).read_bytes()), str(source)
    return str(source).removeprefix("\ufeff"), None


def _first_record(lines: list[str]) -> int:
    for k, ln in enumerate(lines):
        if not ln.lstrip().startswith("@!"):
            return k
    return 0


def _infer_rev(text: str) -> int:
    """Revision from section comments, else from the number of sections before Q (16 for v29-30 ... 19 for
    v33), as each revision added sections at the end."""
    up = text.upper()
    if "SYSTEM-WIDE" in up or re.search(r"^\s*GENERAL\s*,", text, re.MULTILINE):
        return 35
    if "SYSTEM SWITCHING DEVICE" in up:
        return 34
    if "INDUCTION MACHINE" in up:
        return 33
    if "BEGIN GNE" in up:
        return 32
    if "FIXED SHUNT" in up:
        return 31
    ends, tail = 0, False  # tail: data after the last section end (a last section closed by Q)
    for ln in text.splitlines()[3:]:
        toks, _ = tokenize(ln)
        if _is_q(toks):
            break
        if _is_end(toks):
            ends, tail = ends + 1, False
        elif toks:
            tail = True
    n = ends + tail
    return {17: 31, 18: 32, 19: 33}.get(n, 34 if n >= 20 else 30)


def detect_version(text: str) -> int:
    """PSS/E revision of a RAW file: REV from the first record, else the creator comment, else the
    section layout. Raises ValueError for revisions outside 29-35."""
    rev, _ = _detect(text)
    return rev


def _detect(text: str) -> tuple[int, str]:
    """(revision, how): how is "rev" (REV field), "comment" or "inferred"."""
    lines = text.splitlines()
    k = _first_record(lines)
    toks, comment = tokenize(lines[k]) if lines else ([], "")
    rev = _i(_get(toks, 2), 0)
    how = "rev"
    if rev == 0:
        m = _REV_COMMENT.search(comment)
        if m:
            rev, how = int(m.group(1)), "comment"
        else:
            rev, how = _infer_rev(text), "inferred"
    if rev < MIN_REV or rev > MAX_REV:
        raise ValueError(f"PSS/E revision {rev} is not supported (supported: {MIN_REV}-{MAX_REV})")
    return rev, how


def _is_end(toks: list) -> bool:
    return len(toks) == 1 and toks[0] is not None and not isinstance(toks[0], Quoted) and toks[0].strip() == "0"


def _is_q(toks: list) -> bool:
    return len(toks) >= 1 and toks[0] is not None and not isinstance(toks[0], Quoted) and toks[0].strip().upper() == "Q"


def split_raw(text: str, report: ImportReport) -> RawFile:
    """Tokenize the file and split it into sections."""
    rev, how = _detect(text)
    if how == "comment":
        report.warn(f"REV missing from the first record; revision {rev} taken from the file comment")
    elif how == "inferred":
        report.warn(f"REV missing from the first record; revision {rev} inferred from the section layout")
    lines = text.splitlines()
    k0 = _first_record(lines)
    toks, _ = tokenize(lines[k0])
    with _reading(report, "case identification", (Line(k0 + 1, toks),)):
        ic = _i(_get(toks, 0), 0)
        sbase = _f(_get(toks, 1), 100.0)
        basfrq = _f(_get(toks, 5), 60.0)
    if sbase <= 0:
        raise ValueError("SBASE in the first record is missing or not positive")
    titles = [lines[k].strip() for k in (k0 + 1, k0 + 2) if k < len(lines)]
    raw = RawFile(rev=rev, ic=ic, sbase=sbase, basfrq=basfrq, titles=titles)
    if ic != 0:
        report.warn(f"IC={ic}: the file is marked as a change case; it is imported as a complete case")

    order = section_order(rev)
    sec: str | None = None
    pos = -1  # index in `order` of the current section
    k = k0 + 3
    n = len(lines)
    sub_state = None
    ended = any(_is_q(tokenize(t)[0]) for t in titles)  # Q (even where the titles go), or an END OF CASE comment
    while k < n:
        line = lines[k]
        k += 1
        st = line.lstrip()
        if st.startswith("@!"):
            if sec is not None:
                raw.headers.setdefault(sec, []).append(st[2:])
            continue
        toks, comment = tokenize(line)
        if not toks:
            continue
        if sec is None:
            # First data line: system-wide data (v34+) or the bus section.
            first = _s(_get(toks, 0)).upper() if toks else ""
            if first in _SYSWIDE_KEYS:
                sec = SYSWIDE
            else:
                sec, pos = order[0], 0
                raw.sections.setdefault(sec, [])
        if _is_q(toks):
            ended = True
            break
        if sec == SUBST:
            with _reading(report, SUBST, (Line(k, toks),)):
                sub_state = _substation_line(raw, toks, comment, k, sub_state, report)
            if sub_state != "end":
                continue
            sub_state = None
            toks = ["0"]  # fall through: the substation section ended
        if _is_end(toks):
            nxt = None
            m = _BEGIN.search(comment)
            named = _section_name(m.group(1)) if m else None
            if sec == SYSWIDE:
                nxt_pos = 0
            else:
                nxt_pos = pos + 1
            expected = order[nxt_pos] if nxt_pos < len(order) else None
            if named is not None and named != SYSWIDE:
                nxt = named
                if expected is not None and named != expected:
                    report.warn(f"section order differs from the v{rev} layout; following the file's section "
                                "comments", key="section-order",
                                example=f"line {k}: expected {expected}, found {named}")
                pos = order.index(named) if named in order else pos + 1
            elif m is None and re.search(r"END OF CASE", comment, re.IGNORECASE):
                ended = True
                break
            else:
                nxt = expected
                pos = nxt_pos
            if nxt is None:
                sec = "unexpected"
                pos = len(order)
            else:
                sec = nxt
            raw.sections.setdefault(sec, [])
            continue
        if sec == SYSWIDE:
            key = _s(toks[0]).upper()
            if key == "RATING":
                raw.system_wide.setdefault("RATING", []).append([_s(t) for t in toks[1:]])
            else:
                vals = {}
                for t in toks[1:]:
                    s = _s(t)
                    if "=" in s:
                        a, b = s.split("=", 1)
                        vals[a.strip().upper()] = b.strip()
                    elif s:
                        vals[s.upper()] = True
                raw.system_wide[key] = vals
            report.count(SYSWIDE)
            continue
        raw.sections.setdefault(sec, []).append(Line(k, toks, comment))
    if raw.sections.get("unexpected"):
        report.warn("data found after the last section of the revision's layout was ignored",
                    example=f"{len(raw.sections['unexpected'])} line(s)")
    if not ended and sec != "unexpected":
        # Neither Q nor the last section's end: an interrupted copy or download reads as a smaller network.
        where = "before the bus data" if sec in (None, SYSWIDE) else f"in the {sec} data"
        lost = sec in (None, SYSWIDE) or pos < order.index(XFMR)
        report.warn(f"the file ends {where}, without Q: it looks truncated"
                    + ("; the network read from it is incomplete" if lost else ""), key="truncated",
                    example=f"after line {n}")
    return raw


def _substation_line(raw: RawFile, toks, comment, lineno, state, report) -> str:
    """One line of SUBSTATION DATA: substation record, then node, switching-device and terminal records,
    each list ending with a 0 line. Returns the new state ("end" when the section's own 0 line arrives)."""
    if _is_end(toks):
        if state in (None, "sub"):
            return "end"
        return {"node": "switch", "switch": "term", "term": "sub"}[state]
    if state in (None, "sub"):
        raw.substations.append({"num": _i(_get(toks, 0)), "name": _s(_get(toks, 1)), "lat": _f(_get(toks, 2)),
                                "lon": _f(_get(toks, 3)), "nodes": {}, "switches": [], "terminals": [],
                                "line": lineno})
        report.count("substation")
        return "node"
    s = raw.substations[-1]
    if state == "node":
        s["nodes"][_i(_get(toks, 0))] = {"name": _s(_get(toks, 1)), "bus": _i(_get(toks, 2)),
                                         "status": _i(_get(toks, 3), 1)}
        report.count("substation node")
    elif state == "switch":
        s["switches"].append({"ni": _i(_get(toks, 0)), "nj": _i(_get(toks, 1)), "ckt": _s(_get(toks, 2)),
                              "name": _s(_get(toks, 3)), "type": _i(_get(toks, 4), 1),
                              "status": _i(_get(toks, 5), 1), "x": _f(_get(toks, 7), 0.0)})
        report.count("substation switching device")
    else:  # terminal: I, NI, TYPE, then J [K] for branches/transformers, then the equipment id
        rest = [t for t in toks[3:] if t is not None]
        nums = [t for t in rest if not isinstance(t, Quoted)]
        ids = [t for t in rest if isinstance(t, Quoted)]
        s["terminals"].append({"bus": _i(_get(toks, 0)), "ni": _i(_get(toks, 1)),
                               "type": _s(_get(toks, 2)).upper(), "others": [_i(t) for t in nums],
                               "id": _s(ids[-1]) if ids else "1", "line": lineno})
        report.count("substation terminal")
    return state


# ---- records ---------------------------------------------------------------------------------------------
def _columns(raw: RawFile, sec: str, key: str) -> list[str]:
    """Column names of the section's "@!" header line that names column `key` (upper case, without quotes or
    spaces), or [] when the file has no such line. PSS/E writes one header line per record line; it reads records
    by position, so the header only tells layouts of one revision apart (NREG after IREG or last, NOD after CONT or
    last)."""
    for h in raw.headers.get(sec, []):
        names = ["".join(_s(t).upper().split()) for t in tokenize(h)[0] if t is not None]
        if key in names:
            return names
    return []


def _follows(cols: list[str], name: str, before: str) -> bool | None:
    """Whether column `name` comes right after column `before` in a header line; None when the header does not name
    `before`."""
    if before not in cols:
        return None
    return name in cols and cols.index(name) == cols.index(before) + 1


def _quoted_index(toks: list, start: int, stop: int) -> int | None:
    """Index of the last quoted token in toks[start:stop]."""
    found = None
    for k in range(start, min(stop, len(toks))):
        if isinstance(toks[k], Quoted):
            found = k
    return found


def _parse_buses(raw: RawFile, report: ImportReport) -> list[dict]:
    out = []
    warned31 = False
    for ln in _records(raw, BUS, report):
        t = ln.toks
        glbl = raw.rev <= 30 or (raw.rev == 31 and len(t) in (10, 11))
        if raw.rev == 31 and glbl and not warned31:
            report.warn("v31 bus records carry GL/BL (11 fields); read with the v30 bus layout")
            warned31 = True
        b = {"num": _i(_get(t, 0)), "name": _s(_get(t, 1)), "kv": _f(_get(t, 2)), "ide": _i(_get(t, 3), 1),
             "line": ln.no}
        if glbl:
            b.update(gl=_f(_get(t, 4)), bl=_f(_get(t, 5)), area=_i(_get(t, 6), 1), zone=_i(_get(t, 7), 1),
                     vm=_f(_get(t, 8), 1.0), va=_f(_get(t, 9)), owner=_i(_get(t, 10), 1))
        else:
            b.update(gl=0.0, bl=0.0, area=_i(_get(t, 4), 1), zone=_i(_get(t, 5), 1), owner=_i(_get(t, 6), 1),
                     vm=_f(_get(t, 7), 1.0), va=_f(_get(t, 8)))
        if raw.rev >= 33 and not glbl:
            b.update(vmax=_f(_get(t, 9), 1.1), vmin=_f(_get(t, 10), 0.9))
        else:
            b.update(vmax=1.1, vmin=0.9)
        out.append(b)
        report.count(BUS)
    return out


def _parse_loads(raw, report) -> list[dict]:
    out = []
    for ln in _records(raw, LOAD, report):
        t = ln.toks
        d = {"bus": _i(_get(t, 0)), "id": _s(_get(t, 1), "1"), "status": _i(_get(t, 2), 1),
             "area": _i(_get(t, 3), 0), "zone": _i(_get(t, 4), 0),
             "pl": _f(_get(t, 5)), "ql": _f(_get(t, 6)), "ip": _f(_get(t, 7)), "iq": _f(_get(t, 8)),
             "yp": _f(_get(t, 9)), "yq": _f(_get(t, 10)), "dgenp": 0.0, "dgenq": 0.0, "line": ln.no}
        if raw.rev >= 34 and _i(_get(t, 16), 0) == 1:
            d["dgenp"], d["dgenq"] = _f(_get(t, 14)), _f(_get(t, 15))
        out.append(d)
        report.count(LOAD)
    return out


def _parse_fixed_shunts(raw, report) -> list[dict]:
    out = []
    for ln in _records(raw, FSHUNT, report):
        t = ln.toks
        out.append({"bus": _i(_get(t, 0)), "id": _s(_get(t, 1), "1"), "status": _i(_get(t, 2), 1),
                    "gl": _f(_get(t, 3)), "bl": _f(_get(t, 4)), "line": ln.no})
        report.count(FSHUNT)
    return out


def _parse_gens(raw, report) -> list[dict]:
    out = []
    # v35 adds NREG after IREG (and BASLOD after PB). PSS/E 34.8 writes NREG last instead, after WPF, where it moves
    # nothing; the file's header says which. Without one, a v34 record of 30 fields or more has the v35 layout.
    after_ireg = _follows(_columns(raw, GEN, "IREG"), "NREG", "IREG")
    for ln in _records(raw, GEN, report):
        t = ln.toks
        nreg = raw.rev >= 35 or (raw.rev == 34 and len(t) >= 30) if after_ireg is None else after_ireg
        o = 1 if nreg else 0
        out.append({"bus": _i(_get(t, 0)), "id": _s(_get(t, 1), "1"), "pg": _f(_get(t, 2)), "qg": _f(_get(t, 3)),
                    "qt": _f(_get(t, 4), 9999.0), "qb": _f(_get(t, 5), -9999.0), "vs": _f(_get(t, 6), 1.0),
                    "ireg": _i(_get(t, 7), 0), "mbase": _f(_get(t, 8 + o), raw.sbase),
                    "stat": _i(_get(t, 14 + o), 1), "pt": _f(_get(t, 16 + o), 9999.0),
                    "pb": _f(_get(t, 17 + o), -9999.0), "line": ln.no})
        report.count(GEN)
    return out


def _parse_branches(raw, report) -> list[dict]:
    out = []
    for ln in _records(raw, BRANCH, report):
        t = ln.toks
        d = {"i": abs(_i(_get(t, 0))), "j": abs(_i(_get(t, 1))), "ckt": _s(_get(t, 2), "1"),
             "r": _f(_get(t, 3)), "x": _f(_get(t, 4)), "b": _f(_get(t, 5)), "name": "", "line": ln.no}
        if raw.rev >= 34:
            o = 6
            if isinstance(_get(t, 6), Quoted):
                d["name"] = _s(t[6])
                o = 7
            nrate = 12 if len(t) - o >= 19 else 3
            d["rates"] = [_f(_get(t, o + k)) for k in range(3)]
            o += nrate
        else:
            d["rates"] = [_f(_get(t, 6 + k)) for k in range(3)]
            o = 9
        d.update(gi=_f(_get(t, o)), bi=_f(_get(t, o + 1)), gj=_f(_get(t, o + 2)), bj=_f(_get(t, o + 3)),
                 st=_i(_get(t, o + 4), 1))
        out.append(d)
        report.count(BRANCH)
    return out


def _parse_switches(raw, report) -> list[dict]:
    out = []
    for ln in _records(raw, SWITCH, report):
        t = ln.toks
        d = {"i": abs(_i(_get(t, 0))), "j": abs(_i(_get(t, 1))), "ckt": _s(_get(t, 2), "1"), "line": ln.no}
        if isinstance(_get(t, 3), Quoted):  # I, J, CKT, NAME, STYPE, STAT, NSTAT, X, RATE1..3
            d.update(name=_s(t[3]), status=_i(_get(t, 5), 1), x=_f(_get(t, 7)),
                     rates=[_f(_get(t, 8 + k)) for k in range(3)])
        else:  # I, J, CKT, X, RATE1..12, STAT, NSTAT, MET, STYPE, NAME
            d.update(x=_f(_get(t, 3)), rates=[_f(_get(t, 4 + k)) for k in range(3)], status=_i(_get(t, 16), 1),
                     name=_s(_get(t, 20)))
        out.append(d)
        report.count(SWITCH)
    return out


def _winding(raw, toks: list, nod_after_cont: bool | None = None) -> dict:
    """WINDV, NOMV, ANG, ratings, COD, CONT, RMA, RMI, VMA, VMI, NTP and TAB of one winding line. `nod_after_cont`:
    the file's header puts NOD right after CONT (v35) or not (PSS/E 34.8 writes it last, 34.2 not at all); None
    without a header, when a v34+ line of 27 fields or more has it after CONT."""
    w = {"windv": _f(_get(toks, 0), None), "nomv": _f(_get(toks, 1)), "ang": _f(_get(toks, 2))}
    w["rates"] = [_f(_get(toks, 3 + k)) for k in range(3)]
    if raw.rev >= 34 and len(toks) >= 20:
        cod = 15
        r0 = 18 if (len(toks) >= 27 if nod_after_cont is None else nod_after_cont) else 17
    else:
        cod = 6
        r0 = 8
    w["cod"], w["cont"] = _i(_get(toks, cod)), _i(_get(toks, cod + 1))
    w["rma"], w["rmi"] = _f(_get(toks, r0), 1.1), _f(_get(toks, r0 + 1), 0.9)
    w["vma"], w["vmi"] = _f(_get(toks, r0 + 2), 1.1), _f(_get(toks, r0 + 3), 0.9)
    w["ntp"], w["tab"] = _i(_get(toks, r0 + 4), 33), _i(_get(toks, r0 + 5))
    return w


def _parse_transformers(raw, report) -> list[dict]:
    out = []
    lines = raw.sections.get(XFMR, [])
    cols = _columns(raw, XFMR, "WINDV1")
    nod = _follows(cols, "NOD1", "CONT1")
    nod_after_cont = nod or _follows(cols, "NODE1", "CONT1")
    k = 0
    while k < len(lines):
        t = lines[k].toks
        with _reading(report, XFMR, lines[k:k + 1]):
            three = _i(_get(t, 2)) != 0
        nl = 5 if three else 4
        rec = lines[k:k + nl]
        if len(rec) < nl:
            report.skip("transformer", "truncated record at the end of the section", example=f"line {lines[k].no}")
            break
        with _reading(report, XFMR, rec):
            d = {"i": abs(_i(_get(t, 0))), "j": abs(_i(_get(t, 1))), "k": abs(_i(_get(t, 2))),
                 "ckt": _s(_get(t, 3), "1"), "cw": _i(_get(t, 4), 1), "cz": _i(_get(t, 5), 1),
                 "cm": _i(_get(t, 6), 1), "mag1": _f(_get(t, 7)), "mag2": _f(_get(t, 8)), "name": _s(_get(t, 10)),
                 "stat": _i(_get(t, 11), 1), "zcod": _i(_get(t, 21), 0), "line": lines[k].no}
            z = rec[1].toks
            d.update(r12=_f(_get(z, 0)), x12=_f(_get(z, 1)), s12=_f(_get(z, 2), raw.sbase))
            if three:
                d.update(r23=_f(_get(z, 3)), x23=_f(_get(z, 4)), s23=_f(_get(z, 5), raw.sbase),
                         r31=_f(_get(z, 6)), x31=_f(_get(z, 7)), s31=_f(_get(z, 8), raw.sbase),
                         vmstar=_f(_get(z, 9), 1.0), anstar=_f(_get(z, 10)))
                d["w"] = [_winding(raw, rec[n].toks, nod_after_cont) for n in (2, 3, 4)]
                report.count("three-winding transformer")
            else:
                d["w"] = [_winding(raw, rec[2].toks, nod_after_cont),
                          {"windv": _f(_get(rec[3].toks, 0), None), "nomv": _f(_get(rec[3].toks, 1))}]
                report.count("two-winding transformer")
        out.append(d)
        k += nl
    return out


def _parse_impedance_tables(raw, report) -> dict[int, list[tuple[float, complex]]]:
    lines = raw.sections.get(IMPCOR, [])
    tables: dict[int, list[tuple[float, complex]]] = {}
    if raw.rev < 34 and "RE(F1)" not in _columns(raw, IMPCOR, "I"):  # v29-33: I, T1, F1, ..., T11, F11 on one line
        for ln in lines:
            with _reading(report, IMPCOR, (ln,)):
                vals = [_f(x) for x in ln.toks]
            pts = [(vals[k], complex(vals[k + 1], 0.0)) for k in range(1, len(vals) - 1, 2)]
            tables[int(vals[0])] = [(t, f) for t, f in pts if f != 0]
            report.count(IMPCOR)
        return tables
    # v34+: I, then T, Re(F), Im(F) triplets over as many lines as the table needs. A 0, 0, 0 triplet ends it, where
    # PSS/E writes it: after the last point, on the same line.
    num: int | None = None
    pts: list[tuple[float, complex]] = []
    vals: list[float] = []
    for ln in lines:
        with _reading(report, IMPCOR, (ln,)):
            vals += [_f(x) for x in ln.toks]
        if num is None:
            if not vals:
                continue
            num, vals, pts = int(vals[0]), vals[1:], []
        while len(vals) >= 3:
            (t, re_f, im_f), vals = vals[:3], vals[3:]
            if t == re_f == im_f == 0:
                tables[num] = [(t, f) for t, f in pts if f != 0]
                report.count(IMPCOR)
                num = None
                break
            pts.append((t, complex(re_f, im_f)))
        if num is None and vals:
            report.warn("data after an impedance correction table's 0, 0, 0 ignored", example=f"line {ln.no}")
            vals = []
    if num is not None:
        tables[num] = [(t, f) for t, f in pts if f != 0]
        report.count(IMPCOR)
        report.warn("impedance correction table without its closing 0, 0, 0 triplet; read to the end of the section",
                    example=f"table {num}")
    return tables


def _parse_dc2(raw, report) -> list[dict]:
    lines = raw.sections.get(DC2, [])
    out = []
    for k in range(0, len(lines) - 2, 3):
        a, r, v = lines[k].toks, lines[k + 1].toks, lines[k + 2].toks
        with _reading(report, DC2, lines[k:k + 3]):
            out.append({"name": _s(_get(a, 0)), "mdc": _i(_get(a, 1)), "rdc": _f(_get(a, 2)),
                        "setvl": _f(_get(a, 3)), "vschd": _f(_get(a, 4)), "rect": _i(_get(r, 0)),
                        "inv": _i(_get(v, 0)), "line": lines[k].no})
        report.count(DC2)
    return out


def _parse_vsc(raw, report) -> list[dict]:
    lines = raw.sections.get(VSC, [])
    out = []
    for k in range(0, len(lines) - 2, 3):
        a = lines[k].toks
        convs = []
        with _reading(report, VSC, lines[k:k + 3]):
            for c in (lines[k + 1].toks, lines[k + 2].toks):
                convs.append({"bus": _i(_get(c, 0)), "type": _i(_get(c, 1)), "mode": _i(_get(c, 2), 1),
                              "dcset": _f(_get(c, 3)), "acset": _f(_get(c, 4), 1.0)})
            out.append({"name": _s(_get(a, 0)), "mdc": _i(_get(a, 1), 1), "conv": convs, "line": lines[k].no})
        report.count(VSC)
    return out


def _counts(report, sec: str, line, *counts: int) -> list[int]:
    """Record counts a record gives for the lines that follow it, each at least 0: a negative one would send the
    reader back over lines it has read (or nowhere), round and round, so it is reported and read as 0."""
    if any(n < 0 for n in counts):
        report.warn(f"{sec}: a negative record count is read as 0", key=f"raw-count:{sec}",
                    example=f"line {line.no}: {', '.join(str(n) for n in counts)}")
    return [max(0, n) for n in counts]


def _count_mtdc(raw, report) -> list[str]:
    lines = raw.sections.get(MTDC, [])
    names, k = [], 0
    while k < len(lines):
        t = lines[k].toks
        names.append(_s(_get(t, 0)))
        with _reading(report, MTDC, lines[k:k + 1]):
            k += 1 + sum(_counts(report, MTDC, lines[k], _i(_get(t, 1)), _i(_get(t, 2)), _i(_get(t, 3))))
        report.count(MTDC)
    return names


def _count_gne(raw, report) -> list[str]:
    lines = raw.sections.get(GNE, [])
    names, k = [], 0
    while k < len(lines):
        t = lines[k].toks
        names.append(_s(_get(t, 0)))
        with _reading(report, GNE, lines[k:k + 1]):
            (nterm,) = _counts(report, GNE, lines[k], _i(_get(t, 2)))
            nreal, nintg, nchar = _counts(report, GNE, lines[k], *(_i(_get(t, 3 + nterm + q)) for q in range(3)))
        k += 2 + sum(-(-n // 10) for n in (nreal, nintg, nchar))  # every turn moves on by two lines or more
        report.count(GNE)
    return names


def _parse_msline(raw, report) -> list[dict]:
    out = []
    for ln in _records(raw, MSLINE, report):
        t = ln.toks
        nums = [_i(x) for x in t[3:] if x is not None]
        out.append({"i": abs(_i(_get(t, 0))), "j": abs(_i(_get(t, 1))), "id": _s(_get(t, 2)), "nums": nums,
                    "line": ln.no})
        report.count(MSLINE)
    return out


def _parse_swshunts(raw, report) -> list[dict]:
    out = []
    hdr = " ".join(raw.headers.get(SWSHUNT, [])).upper()
    nreg_first = "NREG" in hdr and "RMPCT" in hdr and hdr.index("NREG") < hdr.index("RMPCT")
    nreg_last = "NREG" in hdr and not nreg_first
    for ln in _records(raw, SWSHUNT, report):
        t = ln.toks
        q = _quoted_index(t, 1 if raw.rev < 35 else 2, 12)  # RMIDNT precedes BINIT
        adjm = 0
        if raw.rev >= 35:
            sid, stat, modsw, adjm = _s(_get(t, 1), "1"), _i(_get(t, 4), 1), _i(_get(t, 2)), _i(_get(t, 3))
            binit_at = q + 1 if q is not None and q > 1 else 11
        else:
            sid, modsw = "1", _i(_get(t, 1))
            stat = _i(_get(t, 3), 1) if raw.rev >= 31 else 1
            adjm = _i(_get(t, 2)) if raw.rev >= 31 else 0
            binit_at = q + 1 if q is not None else (7 if raw.rev <= 31 else 10 if raw.rev == 34 and nreg_first else 9)
            if raw.rev == 31 and q is not None and q < 8:
                stat, adjm = 1, 0  # v31 file without ADJM/STAT
        # VSWHI, VSWLO, SWREM (SWREG) sit before RMPCT, 'RMIDNT', BINIT; v35 (and v34 files that carry it there) add
        # NREG after SWREG. PSS/E 34.8 writes NREG last, after the blocks, where the block loop never reaches it.
        nreg = raw.rev >= 35 or (raw.rev == 34 and binit_at == 10)
        rem_at = binit_at - (4 if nreg else 3)
        width = 3 if raw.rev >= 35 else 2  # v35 blocks are (S, N, B), earlier ones (N, B)
        nreg_at = rem_at + 1 if nreg else None
        if nreg_last and not nreg and width == 2 and (len(t) - binit_at - 1) % 2:
            nreg_at = len(t) - 1  # PSS/E 34.8: NREG after the (N, B) pairs
        blocks = []
        for k in range(8):
            at = binit_at + 1 + k * width
            if at + width - 1 >= len(t) or _get(t, at + width - 1) is None:
                break
            on = _i(_get(t, at), 1) if width == 3 else 1
            n, b = _i(_get(t, at + width - 2)), _f(_get(t, at + width - 1))
            if on and n > 0 and b != 0:
                blocks.append((n, b))
        out.append({"bus": _i(_get(t, 0)), "id": sid, "status": stat, "modsw": modsw, "adjm": adjm,
                    "vswhi": _f(_get(t, rem_at - 2), 1.0), "vswlo": _f(_get(t, rem_at - 1), 1.0),
                    "swrem": _i(_get(t, rem_at)), "nreg": _i(_get(t, nreg_at)) if nreg_at else 0,
                    "rmpct": _f(_get(t, binit_at - 2), 100.0), "rmidnt": _s(_get(t, binit_at - 1)),
                    "binit": _f(_get(t, binit_at)), "blocks": blocks, "line": ln.no})
        report.count(SWSHUNT)
    return out


def _parse_facts(raw, report) -> list[dict]:
    out = []
    for ln in _records(raw, FACTS, report):
        t = ln.toks
        out.append({"name": _s(_get(t, 0)), "i": _i(_get(t, 1)), "j": _i(_get(t, 2)), "mode": _i(_get(t, 3), 1),
                    "pdes": _f(_get(t, 4)), "qdes": _f(_get(t, 5)), "line": ln.no})
        report.count(FACTS)
    return out


def _names(raw, sec, report) -> dict[int, str]:
    out = {}
    for ln in _records(raw, sec, report):
        t = ln.toks
        num = _i(_get(t, 0))
        name = _s(_get(t, 4 if sec == AREA else 1))
        out[num] = name or f"{sec.title()} {num}"
        report.count(sec)
    return out


# ---- conversion ------------------------------------------------------------------------------------------
class _UnionFind:
    def __init__(self):
        self.p: dict = {}

    def find(self, a):
        self.p.setdefault(a, a)
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a, b) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def _interp(table: list[tuple[float, complex]], x: float) -> complex:
    pts = sorted(table, key=lambda p: p[0])
    if not pts:
        return complex(1.0, 0.0)
    if x <= pts[0][0]:
        return pts[0][1]
    if x >= pts[-1][0]:
        return pts[-1][1]
    for (x0, f0), (x1, f1) in pairwise(pts):
        if x0 <= x <= x1:
            return f0 + (f1 - f0) * ((x - x0) / (x1 - x0) if x1 != x0 else 0.0)
    return pts[-1][1]


_BRANCH_TERMINALS = ("B", "2", "3")
_DEVICE_TERMINALS = ("D", "V", "A")  # two-terminal DC, VSC DC and FACTS: fixed injections, found by name
_SKIPPED_TERMINALS = ("I", "N")  # induction machines and multi-terminal DC: not modelled, skipped wherever they are


def _get_end(typ: str, rec: dict, end) -> int:
    return rec["conv"][end]["bus"] if typ == "V" else rec[end]


def _set_end(typ: str, rec: dict, end, bus: int) -> None:
    if typ == "V":
        rec["conv"][end]["bus"] = bus
    else:
        rec[end] = bus


def _node_breaker(raw, buses, loads, fshunts, gens, branches, xfmrs, swsh, devices,
                  report) -> tuple[dict[int, int], list[dict]]:
    """Apply SUBSTATION DATA's topology to the bus-branch records (module docstring, "Node-breaker data").

    The records are changed in place: an equipment end attached to a node follows that node's bus, equipment cut
    off by open switching devices or out-of-service nodes goes out of service (a DC, VSC or FACTS device is marked
    `cut`), and a bus whose nodes are all out of service becomes isolated (IDE 4). Every record keeps the bus numbers
    the file gave it (`file_bus`, `file_ends`). `devices` maps the terminal kinds D, V and A to the two-terminal DC,
    VSC and FACTS records. Returns the merge map (bus -> the bus it merged into) and the new buses: one per part of a
    bus that open switching devices cut off and that still connects branches."""
    for d in (*loads, *fshunts, *gens, *swsh):
        d["file_bus"] = d["bus"]
    for d in branches:
        d["file_ends"] = (d["i"], d["j"])
    for d in xfmrs:
        d["file_ends"] = (d["i"], d["j"], d["k"]) if d["k"] else (d["i"], d["j"])
    subs = raw.substations
    if not subs:
        return {}, []
    known: dict[int, dict] = {}
    for b in buses:
        known.setdefault(b["num"], b)

    # Topology: the in-service nodes, joined into parts by closed switching devices.
    uf = _UnionFind()  # keys: (substation index, node number)
    live: dict[tuple[int, int], int] = {}  # in-service node -> its BUS DATA bus, in file order
    with_nodes: set[int] = set()
    for si, s in enumerate(subs):
        for ni, nd in s["nodes"].items():
            nd["at"] = None
            if nd["bus"] not in known:
                report.warn("substation node on a bus that is not in the bus data; ignored", key="node-unknown-bus",
                            example=f"substation {s['num']} node {ni}: bus {nd['bus']}")
                continue
            with_nodes.add(nd["bus"])
            if nd["status"] != 0:
                live[(si, ni)] = nd["bus"]
                uf.find((si, ni))
    nopen = 0
    for si, s in enumerate(subs):
        for sw in s["switches"]:
            if sw["ni"] not in s["nodes"] or sw["nj"] not in s["nodes"]:
                report.warn("substation switching device refers to an unknown node; ignored",
                            example=f"substation {s['num']} nodes {sw['ni']}-{sw['nj']}")
                continue
            if sw["status"] == 0:
                nopen += 1
            elif (si, sw["ni"]) in live and (si, sw["nj"]) in live:
                uf.union((si, sw["ni"]), (si, sw["nj"]))
    nodes_of: dict = {}  # part -> its nodes, in file order
    for key in live:
        nodes_of.setdefault(uf.find(key), []).append(key)

    def on(typ, rec, end) -> bool:
        if typ == "B":
            return rec["st"] > 0
        if typ == "2":
            return rec["stat"] in (1, 3)
        if typ == "3":
            return "ijk".index(end) not in {0: {0, 1, 2}, 2: {1}, 3: {2}, 4: {0}}.get(rec["stat"], set())
        if typ == "D":
            return rec["mdc"] != 0
        if typ == "V":
            return rec["mdc"] != 0 and 0 not in (c["type"] for c in rec["conv"])
        if typ == "A":
            return rec["mode"] != 0
        return (rec["stat"] if typ == "M" else rec["status"]) > 0

    # Terminals: which part each equipment end is attached to.
    singles = {"L": {}, "M": {}, "F": {}, "S": {}}
    for typ, recs in (("L", loads), ("M", gens), ("F", fshunts), ("S", swsh)):
        for d in recs:
            singles[typ].setdefault((d["bus"], d["id"].upper()), d)
    multi: dict[tuple, dict] = {}
    for d in branches:
        multi.setdefault(("B", tuple(sorted(d["file_ends"])), d["ckt"].upper()), d)
    for d in xfmrs:
        multi.setdefault(("3" if d["k"] else "2", tuple(sorted(d["file_ends"])), d["ckt"].upper()), d)
    named: dict[tuple, dict] = {}
    for typ, recs in devices.items():
        for d in recs:
            named.setdefault((typ, d["name"].upper()), d)
    at: dict = {}  # part -> [(kind, record, end, terminal bus, example)]
    cut: list[tuple] = []  # ends on out-of-service nodes or cut-off parts
    own: dict[tuple, int] = {}  # (bus, part) -> the bus's own in-service equipment attached there
    unknown: list[tuple] = []
    for si, s in enumerate(subs):
        for term in s["terminals"]:
            node = s["nodes"].get(term["ni"])
            if node is None:
                report.warn("substation terminal refers to an unknown node; ignored", example=f"line {term['line']}")
                continue
            typ, eid, ib = term["type"], term["id"].upper(), term["bus"]
            ex = f"line {term['line']}: {typ} at bus {ib} #{term['id']}"
            key = (si, term["ni"])
            if typ in singles:
                rec, end = singles[typ].get((ib, eid)), "bus"
            elif typ in _BRANCH_TERMINALS:
                rec = multi.get((typ, tuple(sorted((ib, *term["others"]))), eid))
                end = "ijk"[rec["file_ends"].index(ib)] if rec is not None else None
            elif typ in _DEVICE_TERMINALS:
                rec = named.get((typ, eid))
                ends = {"D": ("rect", "inv"), "V": (0, 1), "A": ("i", "j")}[typ]
                end = next((e for e in ends if rec is not None and _get_end(typ, rec, e) == ib), None)
                if end is None:
                    rec = None
            elif typ in _SKIPPED_TERMINALS:
                continue
            else:
                unknown.append((key, ib, ex))
                continue
            if rec is None:
                report.warn("node-breaker terminal names equipment that is not in the bus-branch data; ignored",
                            key="terminal-missing", example=ex)
                continue
            if key in live:
                r = uf.find(key)
                at.setdefault(r, []).append((typ, rec, end, ib, ex))
                if on(typ, rec, end):
                    own[(ib, r)] = own.get((ib, r), 0) + 1
            else:
                cut.append((typ, rec, end, ib, ex))

    # Each bus keeps one of the parts holding its in-service nodes: the one with most of its own in-service
    # equipment, then most of its nodes, then the first in file order. Its equipment without a terminal record stays
    # there. Buses that keep one part merge into one, numbered by the swing, then a PV bus, then the lowest number.
    share: dict[int, dict] = {}
    for key, b in live.items():
        c = share.setdefault(b, {})
        r = uf.find(key)
        c[r] = c.get(r, 0) + 1
    claims: dict = {}
    for b, c in share.items():
        claims.setdefault(max(c, key=lambda r: (own.get((b, r), 0), c[r])), []).append(b)
    rank = {3: 0, 2: 1, 1: 2, 4: 3}
    number: dict = {}
    merge: dict[int, int] = {}
    for r, bs in claims.items():
        rep = min(bs, key=lambda b: (rank.get(known[b]["ide"], 2), b))
        number[r] = rep
        for b in bs:
            if b != rep:
                merge[b] = rep
        kvs = sorted({known[b]["kv"] for b in bs})
        if len(kvs) > 1:
            report.warn(f"buses joined by closed switching devices have different base kV; the merged bus keeps "
                        f"bus {rep}'s", key="node-merge-kv", example=f"buses {sorted(bs)}: {kvs} kV")
    dead = sorted(with_nodes - set(share))
    for b in dead:
        known[b]["ide"] = 4
        report.warn("every node of a bus is out of service (node STATUS 0): the bus is isolated, as with IDE=4",
                    key="node-dead-bus", example=f"bus {b}")

    # A part no bus kept becomes a bus of its own when branches still meet there; with no live branch, or with one
    # live branch and nothing else (a line whose breaker is open at this end), it is cut off.
    new: list[dict] = []
    nxt = max((b["num"] for b in buses), default=0) + 1
    for r, atts in at.items():
        if r in number:
            continue
        lines = [a for a in atts if a[0] in _BRANCH_TERMINALS and on(*a[:3])]
        rest = [a for a in atts if a[0] not in _BRANCH_TERMINALS and on(*a[:3])]
        if not lines or (len(lines) == 1 and not rest):
            cut += atts
            continue
        first = nodes_of[r][0]
        home = known[live[first]]
        s = subs[first[0]]
        regulating = home["ide"] in (2, 3) and any(a[0] == "M" for a in rest)
        number[r] = nxt
        new.append({**{k: home[k] for k in ("kv", "area", "zone", "owner", "vm", "va", "vmax", "vmin")},
                    "num": nxt, "ide": 2 if regulating else 1, "gl": 0.0, "bl": 0.0, "line": home["line"],
                    "name": f"{home['name']} / {s['nodes'][first[1]]['name'] or f'node {first[1]}'}",
                    "split_from": home["num"], "substation": s["num"], "nodes": [ni for _, ni in nodes_of[r]]})
        report.warn("open switching devices split a bus: a part that still connects branches becomes a bus of its "
                    "own", key="node-split", example=f"bus {home['num']} -> {nxt} (substation {s['num']}, nodes "
                                                      f"{', '.join(str(ni) for _, ni in nodes_of[r])})")
        nxt += 1
    moved = 0
    for r, atts in at.items():
        if r not in number:
            continue
        for typ, rec, end, ib, ex in atts:
            _set_end(typ, rec, end, number[r])
            if r in claims and number[r] != merge.get(ib, ib):
                moved += 1
                report.warn("a node-breaker terminal puts equipment on another bus (its node is that bus's, or is "
                            "closed onto it); the equipment follows the node", key="terminal-move",
                            example=f"{ex} -> bus {number[r]}")
    for typ, rec, end, _, ex in cut:
        if not on(typ, rec, end):
            continue
        if typ == "B":
            rec["st"] = 0
        elif typ == "2":
            rec["stat"] = 0
        elif typ == "3":
            rec.setdefault("cut_windings", set()).add("ijk".index(end))
        elif typ == "M":
            rec["stat"] = 0
        else:
            if typ in singles:
                rec["status"] = 0
            rec["cut"] = True
        report.warn("equipment cut off by open switching devices or out-of-service nodes is out of service",
                    key="node-cut", example=ex)
    for key, ib, ex in unknown:
        if key not in live or number.get(uf.find(key)) != merge.get(ib, ib):
            report.warn("node-breaker terminal of a kind that is not re-attached: the equipment stays on its bus as "
                        "the file has it", key="terminal-kind", example=ex)
    for key in live:
        subs[key[0]]["nodes"][key[1]]["at"] = number.get(uf.find(key))

    # Units joined onto one bus may disagree on the voltage to hold (the first unit's setpoint is used).
    def final(d) -> int:
        return merge.get(d["bus"], d["bus"])

    joined = set(merge.values()) | {final(d) for d in gens if final(d) != d["file_bus"]}
    vs: dict[int, set] = {}
    for d in gens:
        if d["stat"] > 0 and final(d) in joined:
            vs.setdefault(final(d), set()).add(d["vs"])
    for b, v in vs.items():
        if len(v) > 1:
            report.warn("units joined onto one bus by closed switching devices hold different voltage setpoints (VS); "
                        "the bus holds the first unit's", key="node-merge-vs", example=f"bus {b}: {sorted(v)}")
    nsplit = len(new)
    if merge:
        report.warn(f"closed substation switching devices join nodes of different buses; {len(merge)} bus(es) merged "
                    "into their neighbours", key="node-merge")
    nsub, nnode = len(subs), sum(len(s["nodes"]) for s in subs)
    nsw = sum(len(s["switches"]) for s in subs)
    report.warn(f"node-breaker detail collapsed to the bus-branch model: {nsub} substation(s), {nnode} node(s), "
                f"{nsw} switching device(s) ({nopen} open; {moved} terminal re-attachment(s), {len(merge)} bus "
                f"merge(s), {nsplit} bus split(s), {len(dead)} isolated bus(es))", key="node-breaker")
    report.notes.append(f"Node-breaker data: {nsub} substations, {nnode} nodes and {nsw} switching devices ({nopen} "
                        f"open) set the buses: {len(merge)} merged, {nsplit} split off, {len(dead)} isolated.")
    return merge, new


def read_raw(source: str | Path | bytes, case_id: str = "raw", name: str | None = None) -> tuple[Case, ImportReport]:
    """Read a PSS/E RAW file (v29-35) into a `Case` plus an `ImportReport`.

    `source` is a path, the file's bytes, or its text. See the module docstring for the conventions."""
    text, path = _decode(source)
    report = ImportReport(format=FORMAT, files=[path] if path else [])
    raw = split_raw(text, report)
    report.version = str(raw.rev)
    return build_case(raw, report, case_id, name, path), report


def build_case(raw: RawFile, report: ImportReport, case_id: str = "raw", name: str | None = None,
               path: str | None = None) -> Case:
    rev, sbase = raw.rev, raw.sbase
    with _reading(report, f"{SYSWIDE} GENERAL THRSHZ", ()):
        thrshz = _f(raw.system_wide.get("GENERAL", {}).get("THRSHZ"), DEFAULT_THRSHZ) or DEFAULT_THRSHZ
    buses = _parse_buses(raw, report)
    loads = _parse_loads(raw, report)
    fshunts = _parse_fixed_shunts(raw, report)
    gens = _parse_gens(raw, report)
    branches = _parse_branches(raw, report)
    switches = _parse_switches(raw, report)
    xfmrs = _parse_transformers(raw, report)
    areas = _names(raw, AREA, report)
    zones = _names(raw, ZONE, report)
    owners = _names(raw, OWNER, report)
    dc2 = _parse_dc2(raw, report)
    vsc = _parse_vsc(raw, report)
    tables = _parse_impedance_tables(raw, report)
    mtdc = _count_mtdc(raw, report)
    mslines = _parse_msline(raw, report)
    for _ in raw.sections.get(IATRANS, []):
        report.count(IATRANS)
    facts = _parse_facts(raw, report)
    swsh = _parse_swshunts(raw, report)
    gne = _count_gne(raw, report)
    nind = len(raw.sections.get(INDMACH, []))
    for _ in range(nind):
        report.count(INDMACH)

    merge, split = _node_breaker(raw, buses, loads, fshunts, gens, branches, xfmrs, swsh,
                                 {"D": dc2, "V": vsc, "A": facts}, report)

    def B(n: int) -> int:
        return merge.get(n, n)

    # ---- buses ----
    seen: dict[int, int] = {}
    owner: dict[int, int] = {}  # bus -> its OWNER, which .con/.mon/.sub OWNER selections read
    bus_rows: list[list[float]] = []
    names: list[str] = []
    merged_shunt: dict[int, list[float]] = {}  # a merged bus's own GL/BL moves to its representative
    for b in buses:
        if b["num"] in merge:
            acc = merged_shunt.setdefault(B(b["num"]), [0.0, 0.0])
            acc[0] += b["gl"]
            acc[1] += b["bl"]
    for b in [*buses, *split]:
        if b["num"] in seen:
            report.skip("bus", "duplicate bus number", example=f"line {b['line']}: bus {b['num']}")
            continue
        if b["num"] in merge:
            continue
        ide = b["ide"]
        typ = {1: PQ, 2: PV, 3: REF, 4: NONE}.get(ide)
        if typ is None:
            report.warn("unknown bus type code read as PQ", example=f"bus {b['num']} IDE={ide}")
            typ = PQ
        gl, bl = np.add([b["gl"], b["bl"]], merged_shunt.get(b["num"], [0.0, 0.0]))
        seen[b["num"]] = len(bus_rows)
        owner[b["num"]] = b["owner"]
        bus_rows.append([b["num"], typ, 0.0, 0.0, float(gl), float(bl), b["area"], b["vm"], b["va"], b["kv"], b["zone"],
                         b["vmax"], b["vmin"]])
        names.append(b["name"])
    if rev < 33:
        report.notes.append("No bus voltage limits before v33: VMAX/VMIN set to 1.1/0.9 p.u.")
    idx = seen
    nbus0 = len(bus_rows)
    isolated = {int(r[0]) for r in bus_rows if r[1] == NONE}

    def bus_ok(n: int, what: str, example: str) -> bool:
        if B(n) in idx:
            return True
        report.skip(what, "refers to a bus that is not in the bus data", example=example)
        return False

    psse: dict = {"owners": owners, "loads": [], "load_ids": [], "shunts": [], "branch_shunts": [],
                  "xfmr3": [], "multisection": [], "switches": [], "injections": [], "impedance_correction": {},
                  "star_buses": {}}
    file_ends: dict = {"branch": [], "gen": []}  # rows that node-breaker terminals moved off their file buses

    def note_ends(k: int, ends: tuple, now: list) -> None:
        if [B(e) for e in ends] != now:
            file_ends["branch"].append([k, *ends])

    if raw.substations:  # v34/v35 node-breaker: names, coordinates and the bus each node ends up on
        psse["substations"] = [
            {"num": x["num"], "name": x["name"],
             "lat": x["lat"] if x["lat"] or x["lon"] else None, "lon": x["lon"] if x["lat"] or x["lon"] else None,
             "nodes": [[ni, nd["name"], nd.get("at"), nd["status"]] for ni, nd in x["nodes"].items()]}
            for x in raw.substations]
        if merge:
            psse["bus_alias"] = sorted([b, r] for b, r in merge.items())
        if split:
            psse["split_buses"] = [{k: b[k] for k in ("num", "split_from", "substation", "nodes")} for b in split]

    # ---- loads ----
    for d in loads:
        if not bus_ok(d["bus"], "load", f"line {d['line']}"):
            continue
        if d["status"] == 0:
            report.skip("load", _CUT if d.get("cut") else "out of service", example=f"bus {d['bus']} id {d['id']}")
            continue
        r = bus_rows[idx[B(d["bus"])]]
        p = d["pl"] + d["ip"] - d["dgenp"]
        q = d["ql"] + d["iq"] - d["dgenq"]
        r[2] += p
        r[3] += q
        r[4] += d["yp"]
        r[5] += d["yq"]
        if d["ip"] or d["iq"]:
            report.warn("constant-current load components converted to constant power at 1 p.u.",
                        key="load-current", example=f"bus {d['bus']} id {d['id']}")
        if d["dgenp"] or d["dgenq"]:
            report.warn("distributed generation netted out of the load", key="dgen",
                        example=f"bus {d['bus']} id {d['id']}")
        psse["loads"].append({"bus": B(d["bus"]), "id": d["id"], "pl": d["pl"], "ql": d["ql"], "ip": d["ip"],
                              "iq": d["iq"], "yp": d["yp"], "yq": d["yq"], "dgenp": d["dgenp"],
                              "dgenq": d["dgenq"]})
        psse["load_ids"].append([B(d["bus"]), d["id"]])

    # ---- voltage controls (chatlmp.controls): tap changers and switched shunts ----
    controls: dict = {"ltc": [], "shunts": []}

    def shunt_control(d) -> None:
        ex = f"line {d['line']}: bus {d['bus']} #{d['id']}"
        m = d["modsw"]
        if m == 0:
            return
        if m not in (1, 2):
            report.warn(f"switched shunt control MODSW={m} ({_MODSW.get(m, 'unknown mode')}) is not modelled: held at "
                        "BINIT", key=f"swshunt-{m}", example=ex)
            return
        ctrl = B(d["swrem"]) if d["swrem"] else B(d["bus"])
        if ctrl not in idx:
            report.warn("switched shunt controls a bus that is not in the bus data: held at BINIT", example=ex)
            return
        if d["vswhi"] < d["vswlo"]:
            report.warn("switched shunt with VSWHI below VSWLO: held at BINIT", example=ex)
            return
        states = shunt_states(d["blocks"], d["adjm"])
        if len(states) < 2:
            report.warn("switched shunt with no switchable blocks: held at BINIT", example=ex)
            return
        controls["shunts"].append({"bus": B(d["bus"]), "id": d["id"], "controlled": ctrl, "vmin": d["vswlo"],
                                   "vmax": d["vswhi"], "b_init": d["binit"],
                                   "mode": "continuous" if m == 2 else "discrete", "adjm": d["adjm"],
                                   "blocks": [list(x) for x in d["blocks"]], "states": states,
                                   "name": f"{d['bus']} #{d['id']}"})

    def tap_control(k, w, cw, side, t2, own, others, ex, winding) -> None:
        """Winding `w`'s voltage control on branch row k, whose tap side (from bus) is `side`; `own` and `others` are
        the transformer's buses on the winding's side and beyond it (PSS/E's sign of CONT picks the side of a
        remote bus)."""
        cod = w.get("cod", 0)
        if cod == 0:
            return
        if cod < 0:
            controls.setdefault("_off", 0)
            controls["_off"] += 1
            return
        if cod != 1:
            report.warn(f"transformer control COD={cod} ({_COD.get(cod, 'unknown mode')}) is not modelled: the winding "
                        "is held at its ratio", key=f"cod-{cod}", example=ex)
            return
        if not w.get("cont"):
            report.warn("voltage-controlling winding (COD=1) with no controlled bus (CONT=0): held at its ratio",
                        key="cont-0", example=ex)
            return
        cb = B(abs(w["cont"]))
        if cb not in idx:
            report.warn("tap changer controls a bus that is not in the bus data: held at its ratio", example=ex)
            return
        lo = ratio(cw, {**w, "windv": w["rmi"]}, side) / t2
        hi = ratio(cw, {**w, "windv": w["rma"]}, side) / t2
        lo, hi = min(lo, hi), max(lo, hi)
        if not hi > lo > 0 or w["ntp"] < 2 or w["vma"] < w["vmi"]:
            report.warn("tap changer with no tap range (RMA ≤ RMI or NTP < 2) or VMA below VMI: held at its ratio",
                        key="ltc-range", example=ex)
            return
        if w.get("tab"):
            report.warn("a tap-changing winding's impedance correction stays at its case ratio while the tap moves",
                        key="ltc-tab", example=ex)
        on_own = cb in own or (cb not in others and w["cont"] < 0)
        controls["ltc"].append({"branch": k, "winding": winding, "bus": cb, "vmin": w["vmi"], "vmax": w["vma"],
                                "tap_min": lo, "tap_max": hi, "steps": w["ntp"], "sign": 1 if on_own else -1,
                                "name": ex.split(": ", 1)[-1] + (f" w{winding}" if winding > 1 else "")})

    # ---- shunts ----
    for d in fshunts:
        if not bus_ok(d["bus"], "fixed shunt", f"line {d['line']}"):
            continue
        if d["status"] == 0:
            report.skip("fixed shunt", _CUT if d.get("cut") else "out of service",
                        example=f"bus {d['bus']} id {d['id']}")
            continue
        r = bus_rows[idx[B(d["bus"])]]
        r[4] += d["gl"]
        r[5] += d["bl"]
        psse["shunts"].append({"bus": B(d["bus"]), "id": d["id"], "kind": "fixed", "g": d["gl"], "b": d["bl"]})
    for d in swsh:
        if not bus_ok(d["bus"], "switched shunt", f"line {d['line']}"):
            continue
        if d["status"] == 0:
            report.skip("switched shunt", _CUT if d.get("cut") else "out of service", example=f"bus {d['bus']}")
            continue
        bus_rows[idx[B(d["bus"])]][5] += d["binit"]
        psse["shunts"].append({"bus": B(d["bus"]), "id": d["id"], "kind": "switched", "g": 0.0, "b": d["binit"],
                               "modsw": d["modsw"], "adjm": d["adjm"], "vswhi": d["vswhi"], "vswlo": d["vswlo"],
                               "swrem": B(d["swrem"]) if d["swrem"] else 0, "nreg": d["nreg"], "rmpct": d["rmpct"],
                               "rmidnt": d["rmidnt"], "blocks": [list(x) for x in d["blocks"]]})
        shunt_control(d)

    # ---- generators ----
    gen_rows, gen_ids = [], []
    for d in gens:
        if not bus_ok(d["bus"], "generator", f"line {d['line']}"):
            continue
        bus = B(d["bus"])
        stat = 1 if d["stat"] > 0 else 0
        if stat and bus in isolated:
            stat = 0
            report.warn("generator on an isolated (IDE=4) bus taken out of service", key="gen-isolated",
                        example=f"bus {bus} id {d['id']}")
        if d["ireg"] not in (0, d["bus"]) and B(d["ireg"]) != bus:
            report.warn("remote voltage regulation (IREG) is modelled as local regulation", key="ireg",
                        example=f"gen {d['bus']} id {d['id']} regulates {d['ireg']}")
        row = np.zeros(21)
        row[:10] = [bus, d["pg"], d["qg"], d["qt"], d["qb"], d["vs"], d["mbase"], stat, d["pt"], d["pb"]]
        if bus != B(d["file_bus"]):
            file_ends["gen"].append([len(gen_rows), d["file_bus"]])
        gen_rows.append(row)
        gen_ids.append(d["id"])

    # ---- branches ----
    br_rows: list[list[float]] = []
    kinds: list[str] = []
    ckts: list[str] = []

    forced_out = 0  # branches an isolated (IDE=4) bus takes out of service

    def add_branch(f, t, r, x, b, rates, tap, shift, st, kind, ckt, example) -> int:
        nonlocal forced_out
        if st and (int(f) in isolated or int(t) in isolated):
            st = 0
            forced_out += 1
        if r == 0 and x == 0:
            x = thrshz
            report.warn(f"zero-impedance branch given X = THRSHZ ({thrshz:g} p.u.)", key="zero-z", example=example)
        br_rows.append([f, t, r, x, b, rates[0], rates[1], rates[2], tap, shift, st, -360.0, 360.0])
        kinds.append(kind)
        ckts.append(ckt)
        return len(br_rows) - 1

    def branch_shunt(k, bus, g, b, kind):
        if g == 0 and b == 0:
            return
        row = bus_rows[idx[bus]]
        row[4] += g * sbase
        row[5] += b * sbase
        psse["branch_shunts"].append({"branch": k, "bus": bus, "g": g * sbase, "b": b * sbase, "kind": kind})

    for d in branches:
        ex = f"line {d['line']}: {d['i']}-{d['j']} #{d['ckt']}"
        if not (bus_ok(d["i"], "branch", ex) and bus_ok(d["j"], "branch", ex)):
            continue
        f, t = B(d["i"]), B(d["j"])
        if f == t:
            report.skip("branch", _ONE_BUS, example=ex)
            continue
        st = 1 if d["st"] > 0 else 0
        k = add_branch(f, t, d["r"], d["x"], d["b"], d["rates"], 0.0, 0.0, st, BRANCH_LINE, d["ckt"], ex)
        d["row"] = k
        note_ends(k, d["file_ends"], [f, t])
        if br_rows[k][10]:
            branch_shunt(k, f, d["gi"], d["bi"], "line")
            branch_shunt(k, t, d["gj"], d["bj"], "line")
    for d in switches:
        ex = f"line {d['line']}: {d['i']}-{d['j']} #{d['ckt']}"
        if not (bus_ok(d["i"], SWITCH, ex) and bus_ok(d["j"], SWITCH, ex)):
            continue
        f, t = B(d["i"]), B(d["j"])
        if f == t:
            report.skip(SWITCH, _ONE_BUS, example=ex)
            continue
        k = add_branch(f, t, 0.0, max(abs(d["x"]), thrshz), 0.0, d["rates"], 0.0, 0.0,
                       1 if d["status"] > 0 else 0, BRANCH_LINE, d["ckt"], ex)
        psse["switches"].append(k)
    if psse["switches"]:
        report.notes.append(f"{len(psse['switches'])} system switching devices kept as branches with "
                            f"X = max(X, THRSHZ={thrshz:g}).")

    # ---- transformers ----
    kv = {int(r[0]): r[9] for r in bus_rows}
    max_bus = max([int(r[0]) for r in bus_rows], default=0)
    star_next = 10 ** math.ceil(math.log10(max_bus + 1)) + 1 if max_bus > 0 else 1

    def ratio(cw, w, bus) -> float:
        base = kv.get(bus, 0.0)
        nom = w["nomv"] if w["nomv"] > 0 else base
        if cw == 2:
            return w["windv"] / base if base > 0 else w["windv"]
        if cw == 3:
            return w["windv"] * nom / base if base > 0 else w["windv"]
        return w["windv"]

    def table_point(cw, w, bus) -> float:
        if abs(w.get("cod", 0)) == 3:
            return w["ang"]
        if cw == 2:
            nom = w["nomv"] if w["nomv"] > 0 else kv.get(bus, 0.0)
            return w["windv"] / nom if nom > 0 else w["windv"]
        return w["windv"]

    def correction(cw, w, bus, ex) -> complex:
        tab = w.get("tab", 0)
        if not tab:
            return complex(1.0, 0.0)
        if tab not in tables:
            report.warn("transformer refers to a missing impedance correction table; no correction applied",
                        example=ex)
            return complex(1.0, 0.0)
        return _interp(tables[tab], table_point(cw, w, bus))

    def to_system(r, x, cz, s_w, nomv, bus) -> complex:
        base = kv.get(bus, 0.0)
        if cz == 1:
            return complex(r, x)
        if cz == 3:
            r = r * 1e-6 / s_w
            x = math.sqrt(max(x * x - r * r, 0.0))
        nom = nomv if nomv > 0 else base
        scale = (sbase / s_w) * ((nom / base) ** 2 if base > 0 and nom > 0 else 1.0)
        return complex(r, x) * scale

    def magnetizing(d, bus, s_w, ex) -> complex:
        if d["cm"] == 2:
            g = d["mag1"] * 1e-6 / s_w
            b = -math.sqrt(max(d["mag2"] ** 2 - g * g, 0.0))
            base = kv.get(bus, 0.0)
            nom = d["w"][0]["nomv"] if d["w"][0]["nomv"] > 0 else base
            return complex(g, b) * (s_w / sbase) * ((base / nom) ** 2 if base > 0 and nom > 0 else 1.0)
        return complex(d["mag1"], d["mag2"])

    for d in xfmrs:
        three = d["k"] != 0
        ends = [d["i"], d["j"]] + ([d["k"]] if three else [])
        ex = f"line {d['line']}: {'-'.join(map(str, ends))} #{d['ckt']}"
        if not all(bus_ok(e, "transformer", ex) for e in ends):
            continue
        ends = [B(e) for e in ends]
        w = d["w"]
        cw, cz = d["cw"], d["cz"]
        if cw not in (1, 2, 3) or cz not in (1, 2, 3) or d["cm"] not in (1, 2):
            report.warn("transformer CW/CZ/CM code out of range; read as 1", example=ex)
            cw = cw if cw in (1, 2, 3) else 1
            cz = cz if cz in (1, 2, 3) else 1
            d["cm"] = d["cm"] if d["cm"] in (1, 2) else 1
        for n, x in enumerate(w):  # a blank WINDV is 1.0: 1 p.u., or the bus base kV for CW=2
            if x["windv"] is None:
                x["windv"] = (kv.get(ends[n]) or 1.0) if cw == 2 else 1.0
        if not three:
            f, t = ends
            if f == t:
                report.skip("transformer", _ONE_BUS, example=ex)
                continue
            t1, t2 = ratio(cw, w[0], f), ratio(cw, w[1], t)
            z = to_system(d["r12"], d["x12"], cz, d["s12"], w[0]["nomv"], f)
            fac = correction(cw, w[0], f, ex)
            z = z * fac * t2 * t2
            # STAT 2 and 4 take out winding 2 or 1, i.e. the whole two-winding transformer.
            st = 1 if d["stat"] in (1, 3) else 0
            if d["stat"] not in (0, 1):
                report.warn("two-winding transformer with STAT other than 0/1 (2 or 4: out of service)", example=ex)
            k = add_branch(f, t, z.real, z.imag, 0.0, w[0]["rates"], t1 / t2, w[0]["ang"], st,
                           BRANCH_TRANSFORMER, d["ckt"], ex)
            note_ends(k, d["file_ends"], [f, t])
            if fac != 1:
                psse["impedance_correction"][k] = [fac.real, fac.imag]
            tap_control(k, w[0], cw, f, t2, {f}, {t}, ex, 1)
            if br_rows[k][10]:
                y = magnetizing(d, f, d["s12"], ex)
                branch_shunt(k, f, y.real, y.imag, "magnetizing")
            continue
        # three-winding: star expansion
        star = star_next
        star_next += 1
        b1 = bus_rows[idx[ends[0]]]
        # Windings out by STAT, or cut off by node-breaker switching; a star left with one winding is out whole.
        out_w = {0: {0, 1, 2}, 2: {1}, 3: {2}, 4: {0}}.get(d["stat"], set()) | d.get("cut_windings", set())
        if len(out_w) > 1:
            out_w = {0, 1, 2}
        owner[star] = owner.get(ends[0], 0)
        bus_rows.append([star, NONE if len(out_w) == 3 else PQ, 0.0, 0.0, 0.0, 0.0, b1[6], d["vmstar"], d["anstar"],
                         1.0, b1[10], 1.1, 0.9])
        names.append(d["name"] or f"3W {'-'.join(map(str, ends))} #{d['ckt']} star")
        idx[star] = len(bus_rows) - 1
        kv[star] = 1.0
        z12 = to_system(d["r12"], d["x12"], cz, d["s12"], w[0]["nomv"], ends[0])
        z23 = to_system(d["r23"], d["x23"], cz, d["s23"], w[1]["nomv"], ends[1])
        z31 = to_system(d["r31"], d["x31"], cz, d["s31"], w[2]["nomv"], ends[2])
        zs = [(z12 + z31 - z23) / 2, (z12 + z23 - z31) / 2, (z23 + z31 - z12) / 2]
        if d["zcod"] == 1 and any(x.get("tab") for x in w):
            report.warn("ZCOD=1 (correction of bus-to-bus impedances) applied to the star impedances instead",
                        example=ex)
        legs = []
        for n in range(3):
            fac = correction(cw, w[n], ends[n], ex)
            z = zs[n] * fac
            k = add_branch(ends[n], star, z.real, z.imag, 0.0, w[n]["rates"], ratio(cw, w[n], ends[n]),
                           w[n]["ang"], 0 if n in out_w else 1, BRANCH_TRANSFORMER, d["ckt"], ex)
            if fac != 1:
                psse["impedance_correction"][k] = [fac.real, fac.imag]
            legs.append(k)
            tap_control(k, w[n], cw, ends[n], 1.0, {ends[n]}, {*ends, star} - {ends[n]}, ex, n + 1)
        if br_rows[legs[0]][10]:
            y = magnetizing(d, ends[0], d["s12"], ex)
            branch_shunt(legs[0], ends[0], y.real, y.imag, "magnetizing")
        psse["xfmr3"].append({"i": ends[0], "j": ends[1], "k": ends[2], "ckt": d["ckt"], "star": star, "legs": legs})
        if [B(e) for e in d["file_ends"]] != ends:
            psse["xfmr3"][-1]["file"] = list(d["file_ends"])
        psse["star_buses"][star] = [ends[0], ends[1], ends[2], d["ckt"]]
    if psse["xfmr3"]:
        report.notes.append(f"Added star buses {psse['xfmr3'][0]['star']}-{psse['xfmr3'][-1]['star']} for "
                            f"{len(psse['xfmr3'])} three-winding transformers.")

    # ---- isolated buses: their branches are out of service (add_branch), with their line shunts and magnetizing ----
    if isolated:
        report.warn(f"{len(isolated)} isolated (IDE=4) bus(es) kept as type NONE; {forced_out} connected branch(es) "
                    "taken out of service", key="isolated")

    # ---- multi-section lines ----
    line_rows: dict[tuple[int, int], list[int]] = {}
    for d in branches:
        if "row" in d:
            line_rows.setdefault(tuple(sorted((B(d["i"]), B(d["j"])))), []).append(d["row"])

    def chain(path, msid):
        rows, used = [], set()
        for a, b in pairwise(path):
            cands = [r for r in line_rows.get(tuple(sorted((B(a), B(b)))), []) if r not in used]
            if not cands:
                return None
            pick = next((r for r in cands if ckts[r] == msid), cands[0])
            used.add(pick)
            rows.append(pick)
        return rows

    for d in mslines:
        nums = d["nums"]
        tries = [nums[1:], nums] if rev >= 31 else [nums, nums[1:]]
        rows = None
        for dums in tries:
            rows = chain([d["i"], *[x for x in dums if x], d["j"]], d["id"])
            if rows is not None:
                break
        if rows is None:
            report.warn("multi-section line whose sections are not all in the branch data; grouping ignored",
                        example=f"line {d['line']}: {d['i']}-{d['j']} {d['id']}")
            continue
        psse["multisection"].append({"i": B(d["i"]), "j": B(d["j"]), "id": d["id"], "branches": rows})

    # ---- DC links and FACTS as fixed injections ----
    def inject(kind, name, bus, p, q):
        r = bus_rows[idx[B(bus)]]
        r[2] -= p
        r[3] -= q
        psse["injections"].append({"kind": kind, "name": name, "bus": B(bus), "p": p, "q": q})

    for d in dc2:
        ex = f"line {d['line']}: {d['name']} {d['rect']}->{d['inv']}"
        if d.get("cut"):
            report.skip(DC2, _CUT, example=ex)
            continue
        if not (bus_ok(d["rect"], DC2, ex) and bus_ok(d["inv"], DC2, ex)):
            continue
        if d["mdc"] == 0:
            report.skip(DC2, "blocked (MDC=0)", example=ex)
            continue
        R, V, S = d["rdc"], d["vschd"], d["setvl"]
        if d["mdc"] == 2:  # current mode, SETVL in A
            i_ka = abs(S) / 1000.0
            p_inv = V * i_ka
            p_rect = p_inv + R * i_ka * i_ka
        elif S >= 0:  # power at the rectifier; VSCHD is the inverter dc voltage
            i_ka = (-V + math.sqrt(V * V + 4 * R * S)) / (2 * R) if R > 0 else (S / V if V else 0.0)
            p_rect, p_inv = S, S - R * i_ka * i_ka
        else:  # power at the inverter
            i_ka = -S / V if V else 0.0
            p_inv, p_rect = -S, -S + R * i_ka * i_ka
        inject(DC2, d["name"], d["rect"], -p_rect, 0.0)
        inject(DC2, d["name"], d["inv"], p_inv, 0.0)
        report.warn("two-terminal DC line modelled as fixed P injections (rectifier load, inverter generation); "
                    "converter reactive power and controls are not modelled", key="dc2", example=ex)
    for d in vsc:
        ex = f"line {d['line']}: {d['name']}"
        if d.get("cut"):
            report.skip(VSC, _CUT, example=ex)
            continue
        if d["mdc"] == 0:
            report.skip(VSC, "blocked (MDC=0)", example=ex)
            continue
        c1, c2 = d["conv"]
        if not (bus_ok(c1["bus"], VSC, ex) and bus_ok(c2["bus"], VSC, ex)):
            continue
        if 0 in (c1["type"], c2["type"]):
            report.skip(VSC, "a converter is out of service (TYPE=0)", example=ex)
            continue
        pc = next((c for c in (c1, c2) if c["type"] == 2), None)
        if pc is None:
            report.skip(VSC, "no power-controlling converter (TYPE=2)", example=ex)
            continue
        other = c2 if pc is c1 else c1
        inject(VSC, d["name"], pc["bus"], pc["dcset"], 0.0)
        inject(VSC, d["name"], other["bus"], -pc["dcset"], 0.0)
        report.warn("VSC DC line modelled as lossless fixed P injections; converter voltage and power-factor "
                    "control are not modelled", key="vsc", example=ex)
    for d in facts:
        ex = f"line {d['line']}: {d['name']} {d['i']}-{d['j']}"
        if d.get("cut"):
            report.skip(FACTS, _CUT, example=ex)
            continue
        if d["mode"] == 0:
            report.skip(FACTS, "out of service (MODE=0)", example=ex)
            continue
        if d["j"] == 0 or d["mode"] != 1:
            report.warn("FACTS device skipped (shunt-only or a control mode other than 1 is not modelled)",
                        key="facts-skip", example=ex)
            continue
        if not (bus_ok(d["i"], FACTS, ex) and bus_ok(d["j"], FACTS, ex)):
            continue
        inject(FACTS, d["name"], d["i"], -d["pdes"], -d["qdes"])
        inject(FACTS, d["name"], d["j"], d["pdes"], d["qdes"])
        report.warn("FACTS series device modelled as a fixed PDES/QDES transfer from its sending to its "
                    "terminal bus", key="facts", example=ex)
    for nm in mtdc:
        report.warn("multi-terminal DC line skipped (not modelled)", key="mtdc", example=nm)
    for nm in gne:
        report.warn("GNE device skipped (not modelled)", key="gne", example=nm)
    if nind:
        report.skip(INDMACH, "induction machines are not modelled", n=nind)

    # ---- assemble ----
    bus = np.array(bus_rows, dtype=float).reshape(-1, 13)
    if not np.any(bus[:, 1] == REF):
        report.warn("no swing bus (IDE=3); the largest generator's bus becomes the reference")
    gen = np.array(gen_rows, dtype=float).reshape(-1, 21)
    branch = np.array(br_rows, dtype=float).reshape(-1, 13)
    area_names = {a: areas.get(a, f"Area {a}") for a in sorted({int(x) for x in bus[:, 6]})}
    zone_names = {z: zones.get(z, f"Zone {z}") for z in sorted({int(x) for x in bus[:, 10]})}
    title = name or (raw.titles[0] if raw.titles and raw.titles[0] else case_id)
    meta = {
        "source_format": FORMAT,
        "psse_version": rev,
        "gen_ids": gen_ids,
        "owners": owners,
        "bus_owner": [owner.get(int(r[0]), 0) for r in bus_rows],
        "psse": psse,
        "titles": raw.titles,
        "basfrq": raw.basfrq,
    }
    if raw.system_wide:
        psse["system_wide"] = raw.system_wide
    if file_ends["branch"] or file_ends["gen"]:
        psse["file_ends"] = file_ends
    off = controls.pop("_off", 0)
    if off:
        report.notes.append(f"{off} transformer winding(s) carry control data switched off (negative COD): held at "
                            "their ratio.")
    if controls["ltc"] or controls["shunts"]:
        meta["controls"] = {"source": FORMAT, **controls}
        report.notes.append(f"Voltage controls: {len(controls['ltc'])} tap-changing winding(s) (COD 1) and "
                            f"{len(controls['shunts'])} switched shunt(s) (MODSW 1-2) each hold a bus voltage in a band "
                            "(meta[\"controls\"], docs/voltage-controls.md).")
    if path:
        meta["source"] = path
    report.notes.append(f"{nbus0} buses, {len(gen_rows)} generators, {len(br_rows)} branches "
                        f"({sum(k == BRANCH_TRANSFORMER for k in kinds)} transformer legs).")
    return Case(
        id=case_id,
        name=title,
        base_mva=sbase,
        bus=bus,
        gen=gen,
        branch=branch,
        bus_names=names,
        area_names=area_names,
        zone_names=zone_names,
        branch_kind=np.array(kinds, dtype=object),
        branch_ckt=ckts,
        gen_fuel=["unknown"] * len(gen_rows),
        meta=meta,
    )


__all__ = ["Quoted", "build_case", "decode", "detect_version", "read_raw", "section_order", "split_raw", "tokenize"]
