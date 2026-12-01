"""CIM / CGMES importer: IEC 61970-552 CIM/XML profiles (ENTSO-E CGMES 2.4.15 and 3.0) -> `Case` + `ImportReport`.

All files (EQ, TP, SSH, SV, GL and the EQ_BD/TP_BD boundary set, loose or zipped) merge into one object graph
keyed by mRID (`rdf:ID="_x"`, `rdf:about="#_x"` and `urn:uuid:x` are the same object), so a profile only adds
attributes to objects another profile defined. OP and SC are read too (CGMES 3.0 keeps the limits in OP); DL and
DY files are skipped. Two versions of one profile of one model (two hours or variants: the same profile URIs and
modelingAuthoritySet in two headers, or two files of one profile setting the same object, files told apart by
position, not name) are refused, since the later file would silently overwrite the earlier one's values. A file
given twice (the same bytes, e.g. one boundary set zipped with each IGM, or the same but for CRLF line endings) is
read once.

Topology. Buses are TopologicalNodes from TP. Without TP, ConnectivityNodes are collapsed through closed switches
(SSH `Switch.open`, else EQ `normalOpen`; retained switches too) with union-find. On the TP path, TopologicalNodes
joined by a closed retained switch are merged too (a bus-branch case has no zero-impedance switch branches).
`report.notes` says which path was taken.

Conventions (CGMES load sign convention: SSH p/q of machines, injections and converters are positive *out of* the
node, so a producing generator has p < 0):
- Lines, series compensators and equivalent branches: ohms/siemens -> p.u. on the terminal buses' base voltages
  and 100 MVA (a line between buses of different base kV gets the ratio of the bases as its tap). `gch` goes to the
  terminal buses' GS, half each side, and stays there when the line is out (the case has no branch conductance).
- Transformers: each end's r, x, b, g are in ohms/siemens referred to that end's ratedU. An ideal transformer
  sits at each terminal with ratio (tap changer ratio x ratedU) / bus base kV and the tap changer's phase shift;
  impedances lie between them. A 2-winding transformer becomes one branch (from end 1), a 3-winding one a star
  bus (base kV = ratedU of end 1) with one branch per end. Magnetising b is the branch's BR_B (split half and
  half, which reproduces SmallGrid's SV; putting it all on its own end does not); magnetising g goes to the
  end-1 bus GS, and stays there when the transformer is out. Ratio tap changers: ratio = 1 + (step - neutralStep)
  x stepVoltageIncrement / 100 (or the table's ratio); phase tap changers: Linear, Symmetrical, Asymmetrical and
  Tabular (with xMin/xMax reactance curves), at the SSH step. Tap changers are not regulated (see `state`).
  phaseAngleClock (vector-group shift) is ignored with a warning, as the conformity models' SV solutions do.
- Generators (one gen row each): SynchronousMachine (+ GeneratingUnit for P limits and fuel),
  ExternalNetworkInjection, EquivalentInjection, StaticVarCompensator (P = 0, Q limits from its ratings),
  EnergySource and CGMES 3.0 PowerElectronicsConnection. A unit is PV when its equipment's controlEnabled and its
  RegulatingControl (voltage mode, enabled) say so, at the target kV over the regulated bus's base kV; otherwise it
  is a fixed P/Q injection on a PQ bus. MATPOWER has no remote regulation: a unit regulating a remote bus holds
  its own bus at its SV voltage if SV is loaded (the base-case state the remote target produced), else at the
  remote target in p.u. Slack: the unit with the lowest positive referencePriority, else the largest regulating
  unit by Pmax.
- Loads (EnergyConsumer, ConformLoad, NonConformLoad, StationSupply, AsynchronousMachine) are constant P/Q from
  SSH. Shunts at their SSH section count (non-linear points add up section by section).
- HVDC: each AC/DC converter is a fixed P/Q load at its AC terminal from SSH p/q (`targetPpcc` if p is absent),
  with a warning; the DC side is skipped.
- Out of service: `Terminal.connected = false` on any terminal, or SSH `Equipment.inService` /
  EQ `normallyInService` (CGMES 3.0) false. In merged IGMs, an EquivalentInjection at an X-node that lines from two
  files reach is out of service too (with a note): each side's lines replace the other side's equivalent.
- Ratings: OperationalLimitSets on the equipment's terminals (or the equipment). PATL -> RATE_A, TATLs -> RATE_B
  (longest duration) and RATE_C (shortest); current limits convert with sqrt(3) x base kV. Transformers without
  limits use the smallest end ratedS.

CIM before CGMES (CIM14 and older, e.g. ERCOT's CIM10 operations model; by namespace number or by its
TransformerWindings) is refused: TransformerWindings are not read, so the import would drop every transformer.

XML is parsed with ElementTree (expat: no external entities). Any document with a DOCTYPE, and so any entity
declaration, is refused through expat's own DOCTYPE handler before ElementTree reads it.
"""
from __future__ import annotations

import hashlib
import io
import math
import re
import zipfile
from collections import defaultdict
from pathlib import Path
from xml.etree import ElementTree as ET
from xml.parsers import expat

import numpy as np

from ..model.case import (
    ANGMAX,
    ANGMIN,
    BASE_KV,
    BR_B,
    BR_R,
    BR_STATUS,
    BR_X,
    BRANCH_LINE,
    BRANCH_TRANSFORMER,
    BS,
    BUS_AREA,
    BUS_I,
    BUS_TYPE,
    F_BUS,
    GEN_BUS,
    GEN_STATUS,
    GS,
    MBASE,
    PD,
    PG,
    PMAX,
    PMIN,
    PQ,
    PV,
    QD,
    QG,
    QMAX,
    QMIN,
    RATE_A,
    RATE_B,
    RATE_C,
    REF,
    SHIFT,
    T_BUS,
    TAP,
    VA,
    VG,
    VM,
    VMAX,
    VMIN,
    ZONE,
    Case,
)
from .report import ImportReport

BASE_MVA = 100.0
RDF = "{http://www.w3.org/1999/02/22-rdf-syntax-ns#}"
MAX_UNZIPPED = 4 << 30
Q_UNLIMITED = 9999.0
# A tap changer angle a at end i means V(terminal) = V(internal) e^{ja}: MATPOWER SHIFT = a(end 1) - a(end 2).
# This sign reproduces the MicroGrid BE SV angles to 0.004 deg (the opposite sign is off by 3.5 deg).
PHASE_SIGN = 1.0

# Equipment classes in a fixed order, because rows follow it (class by class, then file order). They must not be
# sets: a set's order depends on the process's hash seed, and N-1 pool workers re-import an upload and apply the
# parent's row indices to their own copy.
SWITCHES = ("Switch", "Breaker", "Disconnector", "LoadBreakSwitch", "Fuse", "Jumper", "ProtectedSwitch",
            "Recloser", "Sectionaliser", "DisconnectingCircuitBreaker")
CONNECTORS = ("BusbarSection", "Junction", "Connector")
LINES = ("ACLineSegment", "SeriesCompensator", "EquivalentBranch")
LOADS = ("EnergyConsumer", "ConformLoad", "NonConformLoad", "StationSupply", "AsynchronousMachine")
SHUNTS = ("LinearShuntCompensator", "NonlinearShuntCompensator")
GENS = ("SynchronousMachine", "ExternalNetworkInjection", "EquivalentInjection", "StaticVarCompensator",
        "EnergySource", "PowerElectronicsConnection")
CONVERTERS = ("CsConverter", "VsConverter", "ACDCConverter")
DC_CLASSES = {"DCLineSegment", "DCNode", "DCTerminal", "ACDCConverterDCTerminal", "DCConverterUnit", "DCBusbar",
              "DCGround", "DCSwitch", "DCBreaker", "DCDisconnector", "DCChopper", "DCSeriesDevice", "DCShunt",
              "DCTopologicalNode", "DCTopologicalIsland", "DCLine", "DCEquipmentContainer"}
MODELLED = frozenset(SWITCHES + CONNECTORS + LINES + LOADS + SHUNTS + GENS + CONVERTERS + ("PowerTransformer",))
FUEL_BY_UNIT = {"HydroGeneratingUnit": "hydro", "WindGeneratingUnit": "wind", "SolarGeneratingUnit": "solar",
                "NuclearGeneratingUnit": "nuclear", "ThermalGeneratingUnit": "other",
                "GeneratingUnit": "unknown"}
FOSSIL = {"coal": "coal", "lignite": "coal", "hardCoal": "coal", "brownCoalLignite": "coal", "gas": "gas",
          "oil": "oil", "oilShale": "oil", "peat": "other"}
GEN_FUEL = {"ExternalNetworkInjection": "external", "EquivalentInjection": "equivalent",
            "StaticVarCompensator": "svc", "EnergySource": "other"}
P_SSH = {"SynchronousMachine": "RotatingMachine.p", "ExternalNetworkInjection": "ExternalNetworkInjection.p",
         "EquivalentInjection": "EquivalentInjection.p", "EnergySource": "EnergySource.activePower",
         "PowerElectronicsConnection": "PowerElectronicsConnection.p"}  # a unit's SSH active power (SVC: P = 0)
PEU_FUEL = {"PhotoVoltaicUnit": "solar", "PowerElectronicsWindUnit": "wind", "BatteryUnit": "storage"}

# profile URI fragment -> short name, in merge order (EQ before the profiles that annotate it)
PROFILES = [("EquipmentBoundary", "EQ_BD"), ("TopologyBoundary", "TP_BD"), ("EquipmentCore", "EQ"),
            ("CoreEquipment", "EQ"), ("Equipment", "EQ"), ("ShortCircuit", "SC"), ("Operation", "OP"),
            ("Topology", "TP"), ("SteadyStateHypothesis", "SSH"), ("StateVariables", "SV"),
            ("GeographicalLocation", "GL"), ("Diagram", "DL"), ("Dynamics", "DY")]
RANK = {"EQ_BD": 0, "EQ": 1, "SC": 2, "OP": 2, "TP_BD": 3, "TP": 4, "SSH": 5, "SV": 6, "GL": 7, "DL": 8, "DY": 8,
        "?": 9}
UNUSED_PROFILES = {"DL", "DY"}


# ---- input -----------------------------------------------------------------------------------------------------
def is_cgmes(data: bytes) -> bool:
    """True for CIM RDF/XML (rdf:RDF with an IEC TC57 CIM namespace) or a zip holding such files."""
    if data[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for info in z.infolist():
                    if info.filename.lower().endswith((".xml", ".rdf")):
                        with z.open(info) as f:
                            if is_cgmes(f.read(65536)):
                                return True
        except zipfile.BadZipFile:
            return False
        return False
    head = data[:65536]
    return b"RDF" in head and b"22-rdf-syntax-ns" in head and (
        b"iec.ch/TC57" in head or b"md:FullModel" in head or b"ModelDescription" in head)


def _expand(name: str, data: bytes, out: list[tuple[str, bytes]], depth: int = 0) -> None:
    if data[:4] != b"PK\x03\x04":
        out.append((name, data))
        return
    total = 0
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            total += info.file_size
            if total > MAX_UNZIPPED:
                raise ValueError(f"{name}: expands to more than {MAX_UNZIPPED >> 30} GB")
            inner = z.read(info)
            if inner[:4] == b"PK\x03\x04" and depth == 0:
                _expand(info.filename, inner, out, depth + 1)
            elif inner[:4] != b"PK\x03\x04":
                out.append((info.filename, inner))


def _collect(files) -> list[tuple[str, bytes]]:
    out: list[tuple[str, bytes]] = []
    if isinstance(files, dict):
        for k, v in files.items():
            _expand(str(k), bytes(v), out)
        return out
    paths = [Path(files)] if isinstance(files, (str, Path)) else [Path(p) for p in files]
    for p in paths:
        if p.is_dir():
            for q in sorted(p.rglob("*")):
                if q.is_file() and q.suffix.lower() in (".xml", ".rdf", ".zip"):
                    _expand(q.name, q.read_bytes(), out)
        else:
            _expand(p.name, p.read_bytes(), out)
    return out


def _header(data: bytes) -> tuple[tuple[str, ...], str, str]:
    """(profile URIs, modelingAuthoritySet, scenarioTime) from a file's FullModel header ("" when absent)."""
    head = data[:65536]

    def one(tag: bytes) -> str:
        m = re.search(rb"Model\." + tag + rb">\s*([^<]*?)\s*<", head)
        return m.group(1).decode("utf-8", "replace") if m else ""

    uris = re.findall(rb"Model\.profile>\s*([^<\s]+)\s*<", head)
    return tuple(sorted({u.decode("utf-8", "replace") for u in uris})), one(b"modelingAuthoritySet"), one(
        b"scenarioTime")


def _profile(name: str, data: bytes) -> str:
    uris = re.findall(rb"Model\.profile>\s*([^<\s]+)\s*<", data[:65536])
    found = []
    for u in uris:
        s = u.decode("utf-8", "replace")
        for frag, short in PROFILES:
            if frag in s:
                found.append(short)
                break
    if found:
        return min(found, key=lambda p: RANK[p])
    up = Path(name).stem.upper()
    for short in ("EQ_BD", "TP_BD", "EQBD", "TPBD", "EQ", "TP", "SSH", "SV", "GL", "DL", "DY", "OP", "SC"):
        if re.search(rf"(^|[_\-.]){short}([_\-.]|$)", up):
            return {"EQBD": "EQ_BD", "TPBD": "TP_BD"}.get(short, short)
    return "?"


# ---- the object graph ------------------------------------------------------------------------------------------
class _Root(Exception):
    """The root element started: the prolog, where a DOCTYPE must be, is over."""


def _refuse_doctype(name: str, data: bytes) -> None:
    """Refuse a DOCTYPE (entities can only be declared inside one) through expat's handlers, reading the prolog
    only. Searching the bytes before the first tag is not enough: a comment or processing instruction holding `<x`
    ends that search before the DOCTYPE."""
    def refuse(*_):
        raise ValueError(f"{name}: XML with a DOCTYPE (entity declarations) is refused")

    def root(*_):
        raise _Root

    p = expat.ParserCreate()
    p.StartDoctypeDeclHandler = p.EntityDeclHandler = refuse
    p.StartElementHandler = root
    try:
        for k in range(0, len(data), 1 << 16):
            p.Parse(data[k:k + (1 << 16)], False)
        p.Parse(b"", True)
    except (_Root, expat.ExpatError):  # a malformed file is left to ElementTree, which says where
        return


def _norm(ref: str) -> str:
    """mRID from rdf:ID / rdf:about / rdf:resource; enum URIs reduce to their fragment ("LimitTypeKind.patl")."""
    ref = ref.strip()
    if ref.startswith("#"):
        ref = ref[1:]
    elif ref.startswith("urn:uuid:"):
        ref = ref[9:]
    elif "#" in ref:
        ref = ref.rsplit("#", 1)[1]
    return ref[1:] if ref.startswith("_") else ref


class _Graph:
    def __init__(self) -> None:
        self.objs: dict[str, dict[str, str]] = {}
        self.boundary: set[str] = set()
        self.by_class: dict[str, list[str]] = defaultdict(list)
        self._back: dict[str, dict[str, list[str]]] = {}
        self.cim_ns: set[str] = set()
        self.clash: tuple[str, int, int] | None = None  # (object, first file, second file) of one profile

    def parse(self, name: str, data: bytes, boundary: bool, profile: str = "", file: int = 0) -> int:
        """Merge file number `file` into the graph. Two files of the same `profile` (its header's profile URIs) that
        both set an object's attributes are two versions of one model: the first such object is kept in `clash`."""
        _refuse_doctype(name, data)
        mark = "_by " + profile if profile else None
        n = 0
        depth = 0
        root = None
        for ev, el in ET.iterparse(io.BytesIO(data), events=("start", "end")):
            if ev == "start":
                depth += 1
                if root is None:
                    root = el
                continue
            depth -= 1
            if depth != 1:
                continue
            tag = el.tag
            ns, _, cls = tag[1:].partition("}") if tag.startswith("{") else ("", "", tag)
            rid = el.get(RDF + "ID") or el.get(RDF + "about")
            if cls in ("FullModel", "DifferenceModel") or rid is None:
                root.clear()
                continue
            if "TC57" in ns or "CIM" in ns:
                self.cim_ns.add(ns)
            key = _norm(rid)
            obj = self.objs.get(key)
            if obj is None:
                obj = self.objs[key] = {"_class": cls, "_file": file}
                self.by_class[cls].append(key)
                n += 1
            if boundary:
                self.boundary.add(key)
            if mark and len(el) and obj.setdefault(mark, file) != file and self.clash is None:
                self.clash = (key, obj[mark], file)
            for ch in el:
                a = ch.tag.rsplit("}", 1)[-1]
                res = ch.get(RDF + "resource")
                obj[a] = _norm(res) if res is not None else (ch.text or "").strip()
            root.clear()
        return n

    def cls(self, oid: str | None) -> str | None:
        o = self.objs.get(oid) if oid else None
        return o["_class"] if o else None

    def of(self, *classes: str) -> list[str]:
        return [i for c in classes for i in self.by_class.get(c, [])]

    def get(self, oid: str | None, key: str, default=None):
        o = self.objs.get(oid) if oid else None
        if o is None:
            return default
        return o.get(key, default)

    def f(self, oid: str | None, *keys: str, default: float = float("nan")) -> float:
        for k in keys:
            v = self.get(oid, k)
            if v not in (None, ""):
                try:
                    return float(v)
                except ValueError:
                    pass
        return default

    def b(self, oid: str | None, key: str, default: bool | None = None) -> bool | None:
        v = self.get(oid, key)
        if v is None:
            return default
        return v.strip().lower() in ("true", "1")

    def name(self, oid: str | None) -> str:
        return self.get(oid, "IdentifiedObject.name") or (oid or "")

    def back(self, key: str) -> dict[str, list[str]]:
        idx = self._back.get(key)
        if idx is None:
            idx = defaultdict(list)
            for oid, o in self.objs.items():
                t = o.get(key)
                if t is not None:
                    idx[t].append(oid)
            self._back[key] = idx
        return idx


class _UF:
    def __init__(self) -> None:
        self.p: dict[str, str] = {}

    def find(self, x: str) -> str:
        p = self.p
        p.setdefault(x, x)
        root = x
        while p[root] != root:
            root = p[root]
        while p[x] != root:
            p[x], x = root, p[x]
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[max(ra, rb)] = min(ra, rb)


BUS_COLS = ("BUS_I", "BUS_TYPE", "PD", "QD", "GS", "BS", "BUS_AREA", "VM", "VA", "BASE_KV", "ZONE", "VMAX", "VMIN")
GEN_COLS = ("GEN_BUS", "PG", "QG", "QMAX", "QMIN", "VG", "MBASE", "GEN_STATUS", "PMAX", "PMIN")


def _sv_or_one(v) -> float:
    """A bus's SV voltage magnitude, or 1.0 p.u. where it has none (`nan or 1.0` is NaN, so `or` alone is not enough)."""
    return float(v) if v is not None and np.isfinite(v) and v > 0 else 1.0


def _finite_rows(what: str, rows: np.ndarray, names, cols: tuple[str, ...]) -> None:
    """Refuse a model with a number that is not finite in a bus or generator row (an infinite load, a NaN shunt, an
    infinite unit limit: each reaches every solve on the case), naming the element and the field, as a file that does
    not read is refused."""
    bad = ~np.isfinite(rows[:, : len(cols)])
    if not bad.any():
        return
    hits = [f"{names[i] if i < len(names) else i} {cols[j]}" for i, j in zip(*np.nonzero(bad))]
    raise ValueError(f"{len(hits)} {what} value(s) not finite (inf or NaN in the model's numbers): "
                     + ", ".join(hits[:5]) + (" …" if len(hits) > 5 else ""))


# ---- the importer ----------------------------------------------------------------------------------------------
def read_cgmes(files, case_id: str = "cgmes", name: str | None = None, *, state: str = "ssh"
               ) -> tuple[Case, ImportReport]:
    """Import a CGMES model: `files` is {name: bytes}, a list of paths, or a zip / directory path.

    `state="ssh"` (default) takes tap steps and shunt sections from the SSH hypothesis; `state="sv"` takes them
    from the SV solution (`SvTapStep`, `SvShuntCompensatorSections`), i.e. after the exporting tool's tap and
    shunt controls acted. Use "sv" to compare a power flow against the SV voltages.
    """
    if state not in ("ssh", "sv"):
        raise ValueError("state must be 'ssh' or 'sv'")
    report = ImportReport(format="cgmes")
    raw = _collect(files)
    docs = []
    for fname, data in raw:
        if not is_cgmes(data):
            report.skip("file", "not CIM RDF/XML", example=fname)
            continue
        prof = _profile(fname, data)
        docs.append((RANK[prof], fname, prof, data))
    if not docs:
        raise ValueError("no CIM/CGMES RDF/XML files found")
    docs.sort(key=lambda d: (d[0], d[1]))
    # A file given twice (one boundary set bundled with each IGM) is read once, a copy saved with other line endings
    # too. Files are told apart by their position, not their name: two hours exported under one fixed name (one
    # folder or zip per hour) are two files.
    copies: dict[bytes, int] = {}
    named: dict[str, int] = defaultdict(int)
    kept = []
    for k, d in enumerate(docs):
        first = copies.setdefault(hashlib.sha256(re.sub(rb"\r\n?", b"\n", d[3])).digest(), k)
        if first != k:
            other = docs[first][1]
            report.notes.append(f"{d[1]}: the same bytes as {other}, read once" if d[3] == docs[first][3]
                                else f"{d[1]}: the same as {other} but for its line endings, read once")
            continue
        named[d[1]] += 1
        kept.append((*d, f"{d[1]} [{named[d[1]]}]"))
    docs = [(rank, fname, prof, data, label if named[fname] > 1 else fname)
            for rank, fname, prof, data, label in kept]
    g = _Graph()
    profiles: set[str] = set()
    versions: dict[tuple, tuple[int, str]] = {}
    for i, (_, fname, prof, data, label) in enumerate(docs):
        report.files.append(fname)
        profiles.add(prof)
        if prof in UNUSED_PROFILES:
            report.notes.append(f"{fname}: {prof} profile not used")
            continue
        uris, mas, when = _header(data)
        if mas and uris:
            first, first_when = versions.setdefault((uris, mas), (i, when))
            if first != i:
                at = f", scenarioTime {first_when} and {when}" if first_when != when else ""
                raise ValueError(f"{docs[first][4]} and {label} are two versions of the {prof} profile of one model "
                                 f"({mas}{at}); a later file would overwrite the earlier one's values: upload one "
                                 "version (one hour, one variant) of each profile")
        g.parse(fname, data, boundary=prof.endswith("_BD"), profile=" ".join(uris) or prof.strip("?"), file=i)
        if g.clash:
            oid, first, second = g.clash
            raise ValueError(f"{docs[first][4]} and {docs[second][4]} both set {g.cls(oid)} {g.name(oid)} in the "
                             f"{prof} profile: two versions of one model; upload one version (one hour, one variant) "
                             "of each profile")
    # CIM before CGMES, known by its namespace number or (whatever the namespace is called) its TransformerWindings
    older = sorted((int(v), u) for u in g.cim_ns for v in re.findall(r"CIM-schema-cim(\d+)#", u) if int(v) < 15)
    windings = len(g.by_class.get("TransformerWinding", ()))
    if older or windings:
        ns = ", ".join(sorted(g.cim_ns)) or "no CIM namespace"
        which = f"CIM{older[0][0]} ({older[0][1]})" if older else f"CIM with {windings} TransformerWinding(s) ({ns})"
        raise ValueError(f"{which} predates CGMES: its transformers are TransformerWindings, which this importer does "
                         "not read, so every transformer would be dropped; export the model as CGMES 2.4.15 (CIM16) "
                         "or 3.0 (CIM100)")
    ns = " ".join(sorted(g.cim_ns))
    report.version = "CGMES 3.0" if "CIM100" in ns else ("CGMES 2.4.15" if "cim16" in ns else (ns or None))
    report.notes.append("profiles: " + ", ".join(sorted(p for p in profiles if p != "?")))
    if "SSH" not in profiles:
        report.warn("no SSH profile: every unit is at 0 MW, and loads, tap steps, shunt sections and switch states "
                    "take their EQ defaults", key="no-ssh")
    for cls, ids in sorted(g.by_class.items()):
        report.count(cls, len(ids))
    case = _Builder(g, report, case_id, name or case_id, state).build()
    return case, report


class _Builder:
    def __init__(self, g: _Graph, report: ImportReport, case_id: str, name: str, state: str = "ssh") -> None:
        self.g, self.r, self.case_id, self.case_name, self.state = g, report, case_id, name, state
        self.terms = g.back("Terminal.ConductingEquipment")
        for ids in self.terms.values():
            ids.sort(key=lambda t: (g.f(t, "ACDCTerminal.sequenceNumber", "Terminal.sequenceNumber", default=0), t))

    # ---- helpers ------------------------------------------------------------------------------------------
    def kv(self, bv: str | None) -> float:
        return self.g.f(bv, "BaseVoltage.nominalVoltage")

    def connected(self, t: str) -> bool:
        return self.g.b(t, "ACDCTerminal.connected", self.g.b(t, "Terminal.connected", True))

    def in_service(self, eq: str) -> bool:
        v = self.g.b(eq, "Equipment.inService")
        if v is None:
            v = self.g.b(eq, "Equipment.normallyInService", True)
        return bool(v) and all(self.connected(t) for t in self.terms.get(eq, []))

    def container_vl(self, c: str | None) -> str | None:
        g = self.g
        for _ in range(4):
            k = g.cls(c)
            if k == "VoltageLevel" or k is None:
                return c
            if k == "Bay":
                c = g.get(c, "Bay.VoltageLevel")
            else:
                return None
        return None

    def container_sub(self, c: str | None) -> str | None:
        g = self.g
        for _ in range(4):
            k = g.cls(c)
            if k == "Substation":
                return c
            if k == "VoltageLevel":
                c = g.get(c, "VoltageLevel.Substation")
            elif k == "Bay":
                c = g.get(c, "Bay.VoltageLevel")
            else:
                return None
        return None

    # ---- topology -----------------------------------------------------------------------------------------
    def build_nodes(self) -> None:
        g, r = self.g, self.r
        tns = g.of("TopologicalNode")
        self.use_tp = any(t not in g.boundary for t in tns)
        uf = self.uf = _UF()
        self.node_of_term: dict[str, str | None] = {}
        for t in g.of("Terminal"):
            self.node_of_term[t] = self._raw_node(t)
        merged = 0
        for sw in g.of(*SWITCHES):
            ts = self.terms.get(sw, [])
            if len(ts) != 2:
                continue
            op = g.b(sw, "Switch.open")
            if op is None:
                op = g.b(sw, "Switch.normalOpen", False)
            if op or not self.in_service(sw):
                continue
            a, b = self.node_of_term.get(ts[0]), self.node_of_term.get(ts[1])
            if a and b and uf.find(a) != uf.find(b):
                uf.union(a, b)
                merged += 1
        if self.use_tp:
            r.notes.append("topology: TopologicalNodes from the TP profile"
                           + (f"; {merged} closed retained switch(es) merged their nodes" if merged else ""))
        else:
            r.notes.append(f"topology: no TP profile; ConnectivityNodes collapsed through {merged} closed switch(es)")

    def _raw_node(self, t: str) -> str | None:
        g = self.g
        tn = g.get(t, "Terminal.TopologicalNode")
        cn = g.get(t, "Terminal.ConnectivityNode")
        if self.use_tp:
            if tn is not None and g.cls(tn) != "TopologicalNode":
                # a node no file defines (an EQ/TP pair out of step): the ConnectivityNode's node, not a new bus
                if g.cls(cn) == "ConnectivityNode":
                    self.r.warn("terminal on a TopologicalNode no file defines: its ConnectivityNode's node used",
                                key="tn-missing", example=f"{g.name(g.get(t, 'Terminal.ConductingEquipment'))}: {tn}")
                tn = None
            if tn is None and cn is not None:
                tn = g.get(cn, "ConnectivityNode.TopologicalNode")
            if g.cls(tn) == "TopologicalNode":
                return tn
            # CGMES 3.0 boundary points are EQ_BD ConnectivityNodes that no TopologicalNode covers
            return cn if g.cls(cn) == "ConnectivityNode" else None
        if cn is not None and g.cls(cn) == "ConnectivityNode":
            return cn
        return tn if g.cls(tn) == "TopologicalNode" else None

    def node(self, t: str | None) -> str | None:
        n = self.node_of_term.get(t) if t else None
        return self.uf.find(n) if n else None

    # ---- build --------------------------------------------------------------------------------------------
    def build(self) -> Case:
        g, r = self.g, self.r
        self.build_nodes()
        self._node_info()
        # Equipment that carries terminals but is not modelled here.
        for cls in sorted(g.by_class):
            if cls in DC_CLASSES:
                r.skip(cls, "HVDC DC side not modelled (converters are fixed AC injections)", len(g.by_class[cls]))
        unmodelled = defaultdict(int)
        for eq in self.terms:
            c = g.cls(eq)
            if c and c not in MODELLED and c not in DC_CLASSES:
                unmodelled[c] += 1
        for c, n in sorted(unmodelled.items()):
            r.skip(c, "equipment class not modelled", n)

        self.limits = self._limits()
        # collect the node set from every modelled piece of equipment, then number buses
        self.br: list[dict] = []
        self.gens: list[dict] = []
        self.inj: list[tuple[str, float, float, float, float]] = []  # node, pd, qd, gs, bs
        self.stars: dict[str, dict] = {}
        self._lines()
        self._transformers()
        self._loads()
        self._shunts()
        self._generators()
        self._converters()
        return self._assemble()

    def _ends(self, eq: str, n: int) -> list[str | None] | None:
        ts = self.terms.get(eq, [])
        if len(ts) < n:
            self.r.skip(self.g.cls(eq), f"fewer than {n} terminals", example=self.g.name(eq))
            return None
        nodes = [self.node(t) for t in ts[:n]]
        if any(x is None for x in nodes):
            self.r.skip(self.g.cls(eq), "terminal not on any node (missing TP / boundary set?)",
                        example=self.g.name(eq))
            return None
        return nodes

    # ---- ratings ------------------------------------------------------------------------------------------
    def _limits(self) -> dict[str, dict[str, list[tuple[float, float]]]]:
        """Per terminal or equipment id: {"patl": [(value, unit-kind)], "tatl": [(duration, value, kind)]}."""
        g = self.g
        by_set = g.back("OperationalLimit.OperationalLimitSet")
        out: dict[str, dict] = defaultdict(lambda: {"patl": [], "tatl": []})
        for s in g.of("OperationalLimitSet"):
            owner = g.get(s, "OperationalLimitSet.Terminal") or g.get(s, "OperationalLimitSet.Equipment")
            if owner is None:
                continue
            for lim in by_set.get(s, []):
                kind = g.cls(lim)
                if kind not in ("CurrentLimit", "ApparentPowerLimit", "ActivePowerLimit"):
                    continue
                v = g.f(lim, f"{kind}.value", f"{kind}.normalValue")
                if not np.isfinite(v) or v <= 0:
                    continue
                lt = g.get(lim, "OperationalLimit.OperationalLimitType")
                tk = (g.get(lt, "OperationalLimitType.limitType") or g.get(lt, "OperationalLimitType.kind") or "")
                tk = tk.rsplit(".", 1)[-1].lower()
                dur = g.f(lt, "OperationalLimitType.acceptableDuration")
                inf = g.b(lt, "OperationalLimitType.isInfiniteDuration")
                if tk == "patl" or (not tk and (inf or not np.isfinite(dur))):
                    out[owner]["patl"].append((v, kind))
                elif tk == "tatl" or (not tk and np.isfinite(dur)):
                    out[owner]["tatl"].append((dur if np.isfinite(dur) else 0.0, v, kind))
        return out

    def _mva(self, v: float, kind: str, kv: float) -> float:
        return math.sqrt(3) * kv * v / 1000.0 if kind == "CurrentLimit" else v

    def _rates(self, eq: str, terms_kv: list[tuple[str, float]]) -> tuple[float, float, float]:
        patl, tatl = [], []
        for owner, kv in [(eq, terms_kv[0][1] if terms_kv else 0.0)] + terms_kv:
            lim = self.limits.get(owner)
            if not lim:
                continue
            patl += [self._mva(v, k, kv) for v, k in lim["patl"]]
            tatl += [(d, self._mva(v, k, kv)) for d, v, k in lim["tatl"]]
        a = min(patl) if patl else 0.0
        if not tatl:
            return a, 0.0, 0.0
        durs = sorted({d for d, _ in tatl})
        bval = min(v for d, v in tatl if d == durs[-1])
        cval = min(v for d, v in tatl if d == durs[0])
        return a, bval, cval

    # ---- branches -----------------------------------------------------------------------------------------
    def _node_kv(self, n: str) -> float:
        return self.node_kv.get(n, float("nan"))

    def _lines(self) -> None:
        g = self.g
        for eq in g.of(*LINES):
            c = g.cls(eq)
            nodes = self._ends(eq, 2)
            if nodes is None:
                continue
            if c == "ACLineSegment":
                rr, xx = g.f(eq, "ACLineSegment.r", default=0.0), g.f(eq, "ACLineSegment.x", default=0.0)
                bch, gch = g.f(eq, "ACLineSegment.bch", default=0.0), g.f(eq, "ACLineSegment.gch", default=0.0)
            elif c == "SeriesCompensator":
                rr, xx = g.f(eq, "SeriesCompensator.r", default=0.0), g.f(eq, "SeriesCompensator.x", default=0.0)
                bch = gch = 0.0
            else:
                rr, xx = g.f(eq, "EquivalentBranch.r", default=0.0), g.f(eq, "EquivalentBranch.x", default=0.0)
                r21, x21 = g.f(eq, "EquivalentBranch.r21"), g.f(eq, "EquivalentBranch.x21")
                if (np.isfinite(r21) and abs(r21 - rr) > 1e-9) or (np.isfinite(x21) and abs(x21 - xx) > 1e-9):
                    self.r.warn("EquivalentBranch with asymmetric impedance: r, x (1->2) used",
                                key="eqbranch-asym", example=g.name(eq))
                bch = gch = 0.0
            self.r.count(f"branch:{c}")
            ts = self.terms[eq][:2]
            self.br.append({"mrid": eq, "kind": BRANCH_LINE, "nodes": nodes, "terms": ts, "cls": c,
                            "ohm": (rr, xx, bch, gch), "status": self.in_service(eq)})

    def _step(self, tc: str) -> float:
        g = self.g
        sv = g.back("SvTapStep.TapChanger").get(tc)
        s_sv = g.f(sv[0], "SvTapStep.position") if sv else float("nan")
        s = g.f(tc, "TapChanger.step")
        if self.state == "sv" and np.isfinite(s_sv):
            s = s_sv
        elif np.isfinite(s) and np.isfinite(s_sv) and abs(s - s_sv) > 1e-6:
            self.r.warn("SSH tap step differs from the SV solution's (SSH used; tap controls are not simulated)",
                        key="tap-sv", example=f"{g.name(tc)}: {s:g} vs {s_sv:g}")
        if not np.isfinite(s):
            s = s_sv
        if not np.isfinite(s):
            s = g.f(tc, "TapChanger.normalStep", "TapChanger.neutralStep", default=0.0)
        return s

    def _table_point(self, table: str | None, back_key: str, step: float) -> str | None:
        pts = self.g.back(back_key).get(table, []) if table else []
        for p in pts:
            if abs(self.g.f(p, "TapChangerTablePoint.step", default=-1e9) - step) < 1e-6:
                return p
        return None

    def _ptc_angle(self, tc: str, step: float) -> tuple[float, float]:
        """(angle deg, ratio) of a Linear / Symmetrical / Asymmetrical phase tap changer at a step."""
        g = self.g
        c = g.cls(tc)
        n = step - g.f(tc, "TapChanger.neutralStep", default=0.0)
        du = g.f(tc, "PhaseTapChangerNonLinear.voltageStepIncrement", default=0.0) / 100
        if c == "PhaseTapChangerLinear":
            return n * g.f(tc, "PhaseTapChangerLinear.stepPhaseShiftIncrement", default=0.0), 1.0
        if c == "PhaseTapChangerSymmetrical":
            return math.degrees(2 * math.atan(n * du / 2)), 1.0
        th = math.radians(g.f(tc, "PhaseTapChangerAsymmetrical.windingConnectionAngle", default=90.0))
        u = n * du
        return (math.degrees(math.atan2(u * math.sin(th), 1 + u * math.cos(th))),
                math.hypot(u * math.sin(th), 1 + u * math.cos(th)))

    def _end_tap(self, end: str, ratedU: float) -> tuple[float, float, float, float, float]:
        """(ratio, angle deg, r factor, x factor, x override in ohms or NaN) of the tap changers on one end.

        Linear and non-linear phase tap changers with xMin < xMax set the transformer's series reactance (referred
        to this end) to xMin + (xMax - xMin) (sin(a/2) / sin(a_max/2))^2, a_max the largest angle over the steps.
        """
        g, rep = self.g, self.r
        ratio, angle, rf, xf, x_abs = 1.0, 0.0, 1.0, 1.0, float("nan")
        for tc in g.back("RatioTapChanger.TransformerEnd").get(end, []):
            step = self._step(tc)
            n = step - g.f(tc, "TapChanger.neutralStep", default=0.0)
            table = g.get(tc, "RatioTapChanger.RatioTapChangerTable")
            pt = self._table_point(table, "RatioTapChangerTablePoint.RatioTapChangerTable", step)
            if pt is not None:
                ratio *= g.f(pt, "TapChangerTablePoint.ratio", default=1.0)
                rf *= 1 + g.f(pt, "TapChangerTablePoint.r", default=0.0) / 100
                xf *= 1 + g.f(pt, "TapChangerTablePoint.x", default=0.0) / 100
            else:
                ratio *= 1 + n * g.f(tc, "RatioTapChanger.stepVoltageIncrement", default=0.0) / 100
            nu = g.f(tc, "TapChanger.neutralU")
            if np.isfinite(nu) and nu > 0 and ratedU > 0 and abs(nu / ratedU - 1) > 0.005:
                rep.warn("tap changer neutralU differs from the end's ratedU; ratedU used",
                         key="neutralU", example=g.name(tc))
        for tc in g.back("PhaseTapChanger.TransformerEnd").get(end, []):
            c = g.cls(tc)
            step = self._step(tc)
            if c in ("PhaseTapChangerLinear", "PhaseTapChangerSymmetrical", "PhaseTapChangerAsymmetrical"):
                a, k = self._ptc_angle(tc, step)
                angle += a
                ratio *= k
                lin = "PhaseTapChangerLinear" if c == "PhaseTapChangerLinear" else "PhaseTapChangerNonLinear"
                xmin, xmax = g.f(tc, f"{lin}.xMin"), g.f(tc, f"{lin}.xMax")
                if np.isfinite(xmin) and np.isfinite(xmax) and xmax > xmin + 1e-9:
                    amax = max(abs(self._ptc_angle(tc, g.f(tc, f"TapChanger.{end_step}", default=step))[0])
                               for end_step in ("lowStep", "highStep"))
                    s = math.sin(math.radians(a) / 2) / math.sin(math.radians(amax) / 2) if amax > 0 else 0.0
                    x_abs = xmin + (xmax - xmin) * s * s
            elif c == "PhaseTapChangerTabular":
                table = g.get(tc, "PhaseTapChangerTabular.PhaseTapChangerTable")
                pt = self._table_point(table, "PhaseTapChangerTablePoint.PhaseTapChangerTable", step)
                if pt is None:
                    rep.warn("tabular phase tap changer without a point at its step: neutral used",
                             key="ptc-table", example=g.name(tc))
                    continue
                angle += g.f(pt, "PhaseTapChangerTablePoint.angle", default=0.0)
                ratio *= g.f(pt, "TapChangerTablePoint.ratio", default=1.0)
                rf *= 1 + g.f(pt, "TapChangerTablePoint.r", default=0.0) / 100
                xf *= 1 + g.f(pt, "TapChangerTablePoint.x", default=0.0) / 100
            else:
                rep.warn(f"phase tap changer class {c} not supported: neutral position used",
                         key=f"ptc-{c}", example=g.name(tc))
        return ratio, angle, rf, xf, x_abs

    def _transformers(self) -> None:
        g = self.g
        ends_of = g.back("PowerTransformerEnd.PowerTransformer")
        for pt in g.of("PowerTransformer"):
            ends = sorted(ends_of.get(pt, []), key=lambda e: g.f(e, "TransformerEnd.endNumber", default=0))
            if len(ends) not in (2, 3):
                self.r.skip("PowerTransformer", f"{len(ends)} PowerTransformerEnds", example=g.name(pt))
                continue
            terms = [g.get(e, "TransformerEnd.Terminal") for e in ends]
            nodes = [self.node(t) for t in terms]
            if any(n is None for n in nodes):
                self.r.skip("PowerTransformer", "terminal not on any node", example=g.name(pt))
                continue
            data = []
            said = []  # warnings about the ends, given only if the transformer is kept
            for e, n in zip(ends, nodes, strict=True):
                ru = g.f(e, "PowerTransformerEnd.ratedU", default=float("nan"))
                if not (np.isfinite(ru) and ru > 0):  # mandatory in CGMES; its impedances are referred to it
                    ru = self.kv(g.get(e, "TransformerEnd.BaseVoltage"))
                    if not (np.isfinite(ru) and ru > 0):
                        ru = self._node_kv(n)
                    if not (np.isfinite(ru) and ru > 0):
                        data = None
                        break
                    said.append(("transformer end without ratedU: its base voltage used", "xf-ratedu",
                                 f"{g.name(e)}: {ru:g} kV"))
                ratio, ang, rf, xf, x_abs = self._end_tap(e, ru)
                clock = g.f(e, "PowerTransformerEnd.phaseAngleClock", default=0.0)
                if clock % 12:
                    said.append(("phaseAngleClock (vector-group shift) ignored, as positive-sequence power flows and "
                                 "the conformity models' SV solutions do", "clock", f"{g.name(pt)}: {clock:g}"))
                data.append({"end": e, "ratedU": ru, "ratedS": g.f(e, "PowerTransformerEnd.ratedS", default=0.0),
                             "r": g.f(e, "PowerTransformerEnd.r", default=0.0),
                             "x": g.f(e, "PowerTransformerEnd.x", default=0.0),
                             "b": g.f(e, "PowerTransformerEnd.b", default=0.0),
                             "g": g.f(e, "PowerTransformerEnd.g", default=0.0),
                             "ratio": ratio, "angle": ang, "rf": rf, "xf": xf, "x_abs": x_abs})
            if data is None:
                self.r.skip("PowerTransformer", "an end has no ratedU and no base voltage", example=g.name(pt))
                continue
            for message, key, example in said:
                self.r.warn(message, key=key, example=example)
            # a phase tap changer's xMin/xMax reactance replaces the series reactance, referred to its end
            for d in data:
                if np.isfinite(d["x_abs"]):
                    if len(data) == 3:
                        self.r.warn("phase tap changer reactance curve on a 3-winding transformer ignored",
                                    key="ptc-x3", example=g.name(pt))
                        continue
                    others = sum(o["x"] * (d["ratedU"] / o["ratedU"]) ** 2 for o in data if o is not d)
                    d["x"] = d["x_abs"] - others
            # tabular r/x corrections apply to the whole transformer
            rf = math.prod(d["rf"] for d in data)
            xf = math.prod(d["xf"] for d in data)
            for d in data:
                d["r"] *= rf
                d["x"] *= xf
            status = self.in_service(pt) and all(self.connected(t) for t in terms if t)
            self.r.count(f"transformer:{len(ends)}-winding")
            if len(ends) == 2:
                self.br.append({"mrid": pt, "kind": BRANCH_TRANSFORMER, "nodes": nodes, "terms": terms,
                                "cls": "PowerTransformer", "xf": data, "status": status})
            else:
                star = f"{pt}#star"
                self.stars[star] = {"pt": pt, "kv": data[0]["ratedU"], "node1": nodes[0],
                                    "name": f"{g.name(pt)} star"}
                for k, d in enumerate(data):
                    self.br.append({"mrid": pt, "kind": BRANCH_TRANSFORMER, "nodes": [nodes[k], star],
                                    "terms": [terms[k]], "cls": "PowerTransformer", "leg": d,
                                    "status": status})

    # ---- injections ---------------------------------------------------------------------------------------
    def _one(self, eq: str) -> tuple[str | None, str | None]:
        ts = self.terms.get(eq, [])
        if not ts:
            self.r.skip(self.g.cls(eq), "no terminal", example=self.g.name(eq))
            return None, None
        n = self.node(ts[0])
        if n is None:
            self.r.skip(self.g.cls(eq), "terminal not on any node", example=self.g.name(eq))
        return n, ts[0]

    def _loads(self) -> None:
        g = self.g
        lrc_warned = set()
        for eq in g.of(*LOADS):
            n, _ = self._one(eq)
            if n is None:
                continue
            c = g.cls(eq)
            if c == "AsynchronousMachine":
                p, q = g.f(eq, "RotatingMachine.p", default=0.0), g.f(eq, "RotatingMachine.q", default=0.0)
            else:
                p = g.f(eq, "EnergyConsumer.p", "EnergyConsumer.pfixed")
                q = g.f(eq, "EnergyConsumer.q", "EnergyConsumer.qfixed")
                if not np.isfinite(p):
                    self.r.warn("load without SSH p/q: 0 used", key="load-nopq", example=g.name(eq))
                p = p if np.isfinite(p) else 0.0
                q = q if np.isfinite(q) else 0.0
                lrc = g.get(eq, "EnergyConsumer.LoadResponse")
                if lrc and lrc not in lrc_warned and self._voltage_dependent(lrc):
                    lrc_warned.add(lrc)
                    self.r.warn("voltage-dependent LoadResponseCharacteristic modelled as constant power",
                                key="lrc", example=g.name(lrc))
            self.r.count(f"load:{c}")
            if self.in_service(eq):
                self.inj.append((n, p, q, 0.0, 0.0))

    def _voltage_dependent(self, lrc: str) -> bool:
        g = self.g
        if g.b(lrc, "LoadResponseCharacteristic.exponentModel", False):
            return any(abs(g.f(lrc, f"LoadResponseCharacteristic.{k}VoltageExponent", default=0.0)) > 1e-9
                       for k in "pq")
        return any(abs(g.f(lrc, f"LoadResponseCharacteristic.{k}ConstantPower", default=1.0) - 1) > 1e-9
                   for k in "pq")

    def _shunts(self) -> None:
        g = self.g
        sv_sec = g.back("SvShuntCompensatorSections.ShuntCompensator")
        pts = g.back("NonlinearShuntCompensatorPoint.NonlinearShuntCompensator")
        for eq in g.of(*SHUNTS):
            n, _ = self._one(eq)
            if n is None:
                continue
            sec = g.f(eq, "ShuntCompensator.sections")
            sec_sv = g.f(sv_sec[eq][0], "SvShuntCompensatorSections.sections") if eq in sv_sec else float("nan")
            if not np.isfinite(sec) or (self.state == "sv" and np.isfinite(sec_sv)):
                sec = sec_sv
            if not np.isfinite(sec):
                sec = g.f(eq, "ShuntCompensator.normalSections", default=0.0)
            if g.cls(eq) == "LinearShuntCompensator":
                b = sec * g.f(eq, "LinearShuntCompensator.bPerSection", default=0.0)
                gg = sec * g.f(eq, "LinearShuntCompensator.gPerSection", default=0.0)
            else:
                b = gg = 0.0
                for p in pts.get(eq, []):
                    if g.f(p, "NonlinearShuntCompensatorPoint.sectionNumber", default=1e9) <= sec + 1e-9:
                        b += g.f(p, "NonlinearShuntCompensatorPoint.b", default=0.0)
                        gg += g.f(p, "NonlinearShuntCompensatorPoint.g", default=0.0)
            self.r.count(f"shunt:{g.cls(eq)}")
            if self.in_service(eq):
                kv = self._node_kv(n)
                self.inj.append((n, 0.0, 0.0, gg * kv * kv, b * kv * kv))

    def _converters(self) -> None:
        g = self.g
        for eq in g.of(*CONVERTERS):
            n, _ = self._one(eq)
            if n is None:
                continue
            p = g.f(eq, "ACDCConverter.p", "ACDCConverter.targetPpcc", default=0.0)
            q = g.f(eq, "ACDCConverter.q", default=0.0)
            self.r.warn("HVDC converter modelled as a fixed P/Q load at its AC terminal", key="hvdc",
                        example=f"{g.name(eq)}: p={p:.1f} MW, q={q:.1f} MVAr")
            self.r.count(f"converter:{g.cls(eq)}")
            if self.in_service(eq):
                self.inj.append((n, p, q, 0.0, 0.0))

    def _target_kv(self, rc: str | None) -> float:
        g = self.g
        v = g.f(rc, "RegulatingControl.targetValue")
        mult = (g.get(rc, "RegulatingControl.targetValueUnitMultiplier") or "UnitMultiplier.k").rsplit(".", 1)[-1]
        return v * {"k": 1.0, "none": 1e-3, "M": 1e3}.get(mult, 1.0)

    def _regulation(self, eq: str, own: str) -> tuple[bool, float, str | None]:
        """(regulates voltage, target kV, regulated node) from the equipment's RegulatingControl."""
        g = self.g
        rc = g.get(eq, "RegulatingCondEq.RegulatingControl")
        enabled = g.b(eq, "RegulatingCondEq.controlEnabled", rc is not None)
        c = g.cls(eq)
        if c == "EquivalentInjection":
            on = bool(g.b(eq, "EquivalentInjection.regulationCapability", False)) and bool(
                g.b(eq, "EquivalentInjection.regulationStatus", False))
            return on, g.f(eq, "EquivalentInjection.regulationTarget"), own
        if rc is None:
            if c == "StaticVarCompensator":
                mode = (g.get(eq, "StaticVarCompensator.sVCControlMode") or "").rsplit(".", 1)[-1]
                vset = g.f(eq, "StaticVarCompensator.voltageSetPoint")
                return bool(enabled) and mode == "voltage" and np.isfinite(vset), vset, own
            return False, float("nan"), own
        mode = (g.get(rc, "RegulatingControl.mode") or "RegulatingControlModeKind.voltage").rsplit(".", 1)[-1]
        rc_on = g.b(rc, "RegulatingControl.enabled", True)
        target = self._target_kv(rc)
        node = self.node(g.get(rc, "RegulatingControl.Terminal")) or own
        on = bool(enabled) and bool(rc_on) and mode == "voltage" and np.isfinite(target) and target > 0
        return on, target, node

    def _q_limits(self, eq: str, pg: float) -> tuple[float, float]:
        g = self.g
        c = g.cls(eq)
        if c == "SynchronousMachine":
            curve = g.get(eq, "SynchronousMachine.InitialReactiveCapabilityCurve")
            pts = g.back("CurveData.Curve").get(curve, []) if curve else []
            if pts:
                xs = np.array([g.f(p, "CurveData.xvalue", default=0.0) for p in pts])
                y1 = np.array([g.f(p, "CurveData.y1value", default=0.0) for p in pts])
                y2 = np.array([g.f(p, "CurveData.y2value", default=0.0) for p in pts])
                o = np.argsort(xs)
                lo, hi = float(np.interp(abs(pg), xs[o], y1[o])), float(np.interp(abs(pg), xs[o], y2[o]))
                return min(lo, hi), max(lo, hi)
            lo, hi = g.f(eq, "SynchronousMachine.minQ"), g.f(eq, "SynchronousMachine.maxQ")
        elif c == "StaticVarCompensator":
            kv = self._node_kv(self.node(self.terms[eq][0]))
            cap, ind = g.f(eq, "StaticVarCompensator.capacitiveRating"), g.f(eq, "StaticVarCompensator.inductiveRating")
            hi = kv * kv / abs(cap) if np.isfinite(cap) and cap != 0 else float("nan")
            lo = -kv * kv / abs(ind) if np.isfinite(ind) and ind != 0 else float("nan")
        else:
            lo, hi = g.f(eq, f"{c}.minQ"), g.f(eq, f"{c}.maxQ")
        if not (np.isfinite(lo) and np.isfinite(hi)) or (lo == 0 and hi == 0):
            self.r.warn("generator without reactive limits: unlimited", key="noq", example=g.name(eq))
            return -Q_UNLIMITED, Q_UNLIMITED
        return min(lo, hi), max(lo, hi)

    def _paired_xnodes(self) -> set[str]:
        """Boundary nodes (X-nodes) that branches from two or more files reach: in a merged model each side's lines
        stand in for the other side's boundary EquivalentInjections there."""
        g = self.g
        files: dict[str, set[str]] = defaultdict(set)
        for b in self.br:
            if b["mrid"] in g.boundary:
                continue
            for n in b["nodes"]:
                files[n].add(g.get(b["mrid"], "_file"))
        return {n for n, fs in files.items() if len(fs) > 1
                and any(m in g.boundary for m in self.members.get(n, [n]))}

    def _generators(self) -> None:
        g = self.g
        fossil = g.back("FossilFuel.ThermalGeneratingUnit")
        peu = g.back("PowerElectronicsUnit.PowerElectronicsConnection")
        paired = self._paired_xnodes()
        replaced = 0
        for eq in g.of(*GENS):
            c = g.cls(eq)
            n, _ = self._one(eq)
            if n is None:
                continue
            fuel = GEN_FUEL.get(c, "unknown")
            mbase = BASE_MVA
            prio = 0.0
            status = self.in_service(eq)
            if c == "EquivalentInjection" and n in paired and status:
                status = False  # PowSyBl ignores a paired boundary line's P0/Q0 the same way
                replaced += 1
            if c == "SynchronousMachine":
                p, q = g.f(eq, "RotatingMachine.p", default=0.0), g.f(eq, "RotatingMachine.q", default=0.0)
                gu = g.get(eq, "RotatingMachine.GeneratingUnit")
                gu_on = g.b(gu, "Equipment.inService")  # a GeneratingUnit is Equipment too (CGMES 3.0)
                status = status and (gu_on if gu_on is not None else g.b(gu, "Equipment.normallyInService", True))
                pmax = g.f(gu, "GeneratingUnit.maxOperatingP", "GeneratingUnit.nominalP")
                pmin = g.f(gu, "GeneratingUnit.minOperatingP", default=0.0)
                mbase = g.f(eq, "RotatingMachine.ratedS", default=BASE_MVA) or BASE_MVA
                if not np.isfinite(pmax):
                    pmax = mbase
                kind = (g.get(eq, "SynchronousMachine.operatingMode") or g.get(eq, "SynchronousMachine.type") or "")
                if kind.endswith("condenser"):
                    pmax = pmin = 0.0
                fuel = FUEL_BY_UNIT.get(g.cls(gu) or "", "unknown")
                if g.cls(gu) == "ThermalGeneratingUnit":
                    for ff in fossil.get(gu, []):
                        t = (g.get(ff, "FossilFuel.fossilFuelType") or "").rsplit(".", 1)[-1]
                        if t in FOSSIL:
                            fuel = FOSSIL[t]
                            break
                prio = g.f(eq, "SynchronousMachine.referencePriority", default=0.0)
            elif c == "ExternalNetworkInjection":
                p = g.f(eq, "ExternalNetworkInjection.p", default=0.0)
                q = g.f(eq, "ExternalNetworkInjection.q", default=0.0)
                pmax = g.f(eq, "ExternalNetworkInjection.maxP", default=float("nan"))
                pmin = g.f(eq, "ExternalNetworkInjection.minP", default=float("nan"))
                prio = g.f(eq, "ExternalNetworkInjection.referencePriority", default=0.0)
            elif c == "EquivalentInjection":
                p, q = g.f(eq, "EquivalentInjection.p", default=0.0), g.f(eq, "EquivalentInjection.q", default=0.0)
                pmax = g.f(eq, "EquivalentInjection.maxP", default=float("nan"))
                pmin = g.f(eq, "EquivalentInjection.minP", default=float("nan"))
            elif c == "StaticVarCompensator":
                p, q = 0.0, g.f(eq, "StaticVarCompensator.q", default=0.0)
                pmax = pmin = 0.0
            elif c == "EnergySource":
                p = g.f(eq, "EnergySource.activePower", default=0.0)
                q = g.f(eq, "EnergySource.reactivePower", default=0.0)
                pmax = pmin = float("nan")
            else:  # PowerElectronicsConnection
                p = g.f(eq, "PowerElectronicsConnection.p", default=0.0)
                q = g.f(eq, "PowerElectronicsConnection.q", default=0.0)
                mbase = g.f(eq, "PowerElectronicsConnection.ratedS", default=BASE_MVA) or BASE_MVA
                units = peu.get(eq, [])
                pmax = sum(g.f(u, "PowerElectronicsUnit.maxP", default=0.0) for u in units) if units else mbase
                pmin = sum(g.f(u, "PowerElectronicsUnit.minP", default=0.0) for u in units) if units else 0.0
                fuel = next((PEU_FUEL[g.cls(u)] for u in units if g.cls(u) in PEU_FUEL), "other")
            if status and c in P_SSH and g.get(eq, P_SSH[c]) in (None, ""):
                self.r.warn("generator without SSH p: 0 MW used", key="gen-nop", example=g.name(eq))
            pg, qg = -p, -q
            if not np.isfinite(pmax):
                pmax = max(pg, 0.0)
            if not np.isfinite(pmin):
                pmin = min(pg, 0.0)
            if pg > pmax + 1e-6:
                pmax = pg
            if pg < pmin - 1e-6:
                pmin = pg
            qmin, qmax = self._q_limits(eq, pg)
            reg, target, rnode = self._regulation(eq, n)
            vg = float("nan")
            if reg:
                kv_r = self._node_kv(rnode)
                vg = target / kv_r if kv_r > 0 else float("nan")
                if rnode != n:
                    own_sv = self.node_sv.get(n)
                    if own_sv is not None:
                        vg = own_sv[0]
                        self.r.warn("remote voltage regulation: the unit's own bus is held at its SV voltage",
                                    key="remote-reg-sv", example=g.name(eq))
                    else:
                        self.r.warn("remote voltage regulation: the remote target is applied at the unit's own bus",
                                    key="remote-reg", example=g.name(eq))
                if not np.isfinite(vg) or vg < 0.5 or vg > 1.5:
                    self.r.warn("implausible voltage target ignored (unit treated as PQ)", key="bad-vg",
                                example=f"{g.name(eq)}: {target}")
                    reg, vg = False, float("nan")
            self.r.count(f"gen:{c}")
            self.gens.append({"mrid": eq, "node": n, "pg": pg, "qg": qg, "qmax": qmax, "qmin": qmin, "vg": vg,
                              "mbase": mbase, "status": status, "pmax": pmax, "pmin": pmin,
                              "fuel": fuel, "reg": reg, "prio": prio, "name": g.name(eq), "cls": c})
        if replaced:
            self.r.notes.append(f"{replaced} EquivalentInjection(s) at X-nodes that both sides' lines reach are out of "
                                "service: in the merged model the other side's lines replace them")

    # ---- nodes: base kV, names, substations -------------------------------------------------------------
    def _node_info(self) -> None:
        g = self.g
        members: dict[str, list[str]] = defaultdict(list)
        for n in dict.fromkeys(n for n in self.node_of_term.values() if n):  # ordered, unlike a set
            members[self.uf.find(n)].append(n)
        self.members = members
        self.node_kv: dict[str, float] = {}
        self.node_meta: dict[str, dict] = {}
        bbs_on = defaultdict(list)  # node -> busbar section names (CN path naming)
        for bb in g.of("BusbarSection"):
            for t in self.terms.get(bb, []):
                n = self.node_of_term.get(t)
                if n:
                    bbs_on[n].append(g.name(bb))
        for root, ms in members.items():
            ms.sort(key=lambda m: (g.name(m), m))
            kv, vl, sub, name, rep = float("nan"), None, None, None, ms[0]
            for m in ms:
                c = g.cls(m)
                cont = g.get(m, f"{c}.ConnectivityNodeContainer")
                if not np.isfinite(kv):
                    kv = self.kv(g.get(m, "TopologicalNode.BaseVoltage"))
                if not np.isfinite(kv):
                    tn = g.get(m, "ConnectivityNode.TopologicalNode")
                    kv = self.kv(g.get(tn, "TopologicalNode.BaseVoltage"))
                vl = vl or self.container_vl(cont)
                sub = sub or self.container_sub(cont)
                if not np.isfinite(kv):
                    kv = self.kv(g.get(self.container_vl(cont), "VoltageLevel.BaseVoltage"))
            if self.use_tp:
                name = g.name(rep)
            else:
                bbs = sorted(b for m in ms for b in bbs_on.get(m, []))
                tns = sorted(g.name(g.get(m, "ConnectivityNode.TopologicalNode")) for m in ms
                             if g.get(m, "ConnectivityNode.TopologicalNode"))
                name = (bbs or tns or [g.name(rep)])[0]
            self.node_kv[root] = kv
            self.node_meta[root] = {"vl": vl, "sub": sub, "name": name, "rep": rep}
        # SV voltages per node (p.u. of the node's base kV, degrees)
        tn_root: dict[str, str] = {}
        if self.use_tp:
            for tn in g.of("TopologicalNode"):
                tn_root[tn] = self.uf.find(tn)
        else:
            for cn in g.of("ConnectivityNode"):
                tn = g.get(cn, "ConnectivityNode.TopologicalNode")
                if tn:
                    tn_root[tn] = self.uf.find(cn)
        self.node_sv: dict[str, tuple[float, float]] = {}
        sv_kv: dict[str, tuple[float, float]] = {}
        for sv in g.of("SvVoltage"):
            root = tn_root.get(g.get(sv, "SvVoltage.TopologicalNode"))
            v, a = g.f(sv, "SvVoltage.v"), g.f(sv, "SvVoltage.angle")
            if root and np.isfinite(v) and v > 0 and root not in sv_kv:
                sv_kv[root] = (v, (a + 180.0) % 360.0 - 180.0 if np.isfinite(a) else 0.0)
        # nodes still without a base voltage take one from their equipment
        for t, n in self.node_of_term.items():
            root = self.uf.find(n) if n else None
            if root and not np.isfinite(self.node_kv[root]):
                eq = g.get(t, "Terminal.ConductingEquipment")
                kv = self.kv(g.get(eq, "ConductingEquipment.BaseVoltage"))
                if np.isfinite(kv):
                    self.node_kv[root] = kv
        for root, (v, a) in sv_kv.items():
            if self.node_kv.get(root, 0) > 0:
                self.node_sv[root] = (v / self.node_kv[root], a)

    # ---- assembly -----------------------------------------------------------------------------------------
    def _assemble(self) -> Case:
        g, r = self.g, self.r
        for s, st in self.stars.items():
            self.node_kv[s] = st["kv"]
            m1 = self.node_meta.get(st["node1"], {})
            self.node_meta[s] = {"vl": None, "sub": m1.get("sub"), "name": st["name"], "rep": s}
        used = list(dict.fromkeys([*self.stars, *(n for b in self.br for n in b["nodes"]),
                                   *(u["node"] for u in self.gens), *(inj[0] for inj in self.inj)]))
        for n in used:
            if not np.isfinite(self.node_kv.get(n, float("nan"))) or self.node_kv[n] <= 0:
                r.warn("node without a base voltage: 1 kV used", key="nokv", example=self.node_meta[n]["name"])
                self.node_kv[n] = 1.0

        def sub_name(n):
            m = self.node_meta[n]
            return g.name(m["sub"]) if m["sub"] else m["name"]

        order = sorted(used, key=lambda n: (sub_name(n), self.node_meta[n]["name"], n))
        nb = len(order)
        idx = {n: i for i, n in enumerate(order)}
        kv = np.array([self.node_kv[n] for n in order])

        # substations (a node outside any substation, e.g. a boundary X-node, is its own site)
        sub_key = [self.node_meta[n]["sub"] or f"node:{n}" for n in order]
        sub_ids: dict[str, int] = {}
        for k in sub_key:
            sub_ids.setdefault(k, len(sub_ids))
        bus_sub = np.array([sub_ids[k] for k in sub_key], dtype=int)
        sub_names = {i: (g.name(k) if not k.startswith("node:") else self.node_meta[k[5:]]["name"])
                     for k, i in sub_ids.items()}

        bus = np.zeros((nb, 13))
        bus[:, BUS_I] = np.arange(1, nb + 1)
        bus[:, BUS_TYPE] = PQ
        bus[:, VM] = 1.0
        bus[:, BASE_KV] = kv
        bus[:, ZONE] = 1
        bus[:, VMAX], bus[:, VMIN] = 1.1, 0.9
        for i, n in enumerate(order):
            vl = self.node_meta[n]["vl"]
            hi, lo = g.f(vl, "VoltageLevel.highVoltageLimit"), g.f(vl, "VoltageLevel.lowVoltageLimit")
            if np.isfinite(hi) and hi > 0:
                bus[i, VMAX] = hi / kv[i]
            if np.isfinite(lo) and lo > 0:
                bus[i, VMIN] = lo / kv[i]
        for n, p, q, gs, bs in self.inj:
            i = idx[n]
            bus[i, PD] += p
            bus[i, QD] += q
            bus[i, GS] += gs
            bus[i, BS] += bs

        # state variables (validation and warm start)
        sv_vm = [None] * nb
        sv_va = [None] * nb
        for n, (v, a) in self.node_sv.items():
            if n in idx:
                sv_vm[idx[n]], sv_va[idx[n]] = v, a
        have_sv = any(v is not None for v in sv_vm)
        branch, kinds, br_mrid = self._branch_rows(idx, kv, bus)
        # The SV state is the starting point when it covers most buses (buses without one, e.g. dead islands, take
        # a neighbour's). A sparse one (the boundary set's alone, or a TP-less import) would mix solved angles with
        # flat ones, which Newton may not recover from: the case then starts flat.
        stars = {idx[s] for s in self.stars}
        covered = sum(sv_vm[i] is not None for i in range(nb) if i not in stars)
        if have_sv and covered >= 0.5 * (nb - len(stars)):
            start = self._fill([None if sv_vm[i] is None else (sv_vm[i], sv_va[i]) for i in range(nb)], idx, branch)
            for i, st in enumerate(start):
                if st is not None and i not in stars:
                    bus[i, VM], bus[i, VA] = st
        elif have_sv:
            self.r.notes.append("SV voltages cover only part of the buses: the case starts flat")
        # star buses start at the admittance-weighted mean of their legs' terminal voltages seen through the taps
        for s in self.stars:
            j = idx[s]
            legs = np.flatnonzero(branch[:, T_BUS] == j + 1)
            if len(legs) == 0:
                continue
            fb = branch[legs, F_BUS].astype(int) - 1
            tap = np.where(branch[legs, TAP] == 0, 1.0, branch[legs, TAP])
            v = bus[fb, VM] * np.exp(1j * np.deg2rad(bus[fb, VA] - branch[legs, SHIFT])) / tap
            w = 1 / np.maximum(np.abs(branch[legs, BR_R] + 1j * branch[legs, BR_X]), 1e-6)
            vs = np.sum(w * v) / np.sum(w)
            bus[j, VM], bus[j, VA] = abs(vs), np.rad2deg(np.angle(vs))
        gen, fuels, gen_mrid, gen_ids = self._gen_rows(idx, bus, sv_vm)

        # areas: geographical regions when there are several, else sub-regions
        sgr = [g.get(self.node_meta[n]["sub"], "Substation.Region") for n in order]
        gr = [g.get(s, "SubGeographicalRegion.Region") for s in sgr]
        regions = gr if len({x for x in gr if x}) > 1 else sgr
        regions = self._fill(list(regions), idx, branch)
        names = sorted({x for x in regions if x}, key=lambda x: (g.name(x), x))
        area_of = {x: k + 1 for k, x in enumerate(names)}
        bus[:, BUS_AREA] = [area_of.get(x, 1) for x in regions]
        area_names = {k + 1: g.name(x) for k, x in enumerate(names)} or {1: self.case_name}

        lon, lat, geo = self._coordinates(order, idx, branch)

        bus_names = []
        for n in order:
            nm = self.node_meta[n]["name"]
            bus_names.append(nm or f"{sub_name(n)} {self.node_kv[n]:g} kV")
        meta = {"source_format": "cgmes", "gen_ids": gen_ids, "cgmes_version": r.version,
                "cim": {"bus_mrid": [self.node_meta[n]["rep"] for n in order], "branch_mrid": br_mrid,
                        "gen_mrid": gen_mrid}}
        merged = {self.node_meta[n]["rep"]: [m for m in self.members[n] if m != self.node_meta[n]["rep"]]
                  for n in order if len(self.members.get(n, [])) > 1}
        if merged and self.use_tp:
            meta["cim"]["merged_nodes"] = merged
        if have_sv:
            meta["cim"]["sv_vm"] = sv_vm
            meta["cim"]["sv_va"] = sv_va
        if geo:
            meta["coordinates"] = "cgmes-gl"
        _finite_rows("bus", bus, bus_names, BUS_COLS)  # branch rows are checked (and skipped) as they are built
        _finite_rows("generator", gen, gen_mrid, GEN_COLS)
        case = Case(id=self.case_id, name=self.case_name, base_mva=BASE_MVA, bus=bus, gen=gen, branch=branch,
                    bus_names=bus_names, bus_lon=lon, bus_lat=lat, geo=geo, bus_sub=bus_sub, sub_names=sub_names,
                    area_names=area_names, zone_names={1: "1"}, branch_kind=np.array(kinds, dtype=object),
                    gen_fuel=fuels, meta=meta)
        r.count("bus", nb)
        r.count("branch", case.nl)
        r.count("generator", case.ng)
        return case

    def _branch_rows(self, idx, kv, bus):
        g, r = self.g, self.r
        rows, kinds, mrids = [], [], []
        for b in self.br:
            f, t = idx[b["nodes"][0]], idx[b["nodes"][1]]
            if f == t:
                r.skip(b["cls"], "both ends on the same bus", example=g.name(b["mrid"]))
                continue
            row = np.zeros(13)
            row[F_BUS], row[T_BUS] = f + 1, t + 1
            row[BR_STATUS] = 1.0 if b["status"] else 0.0
            row[ANGMIN], row[ANGMAX] = -360.0, 360.0
            kvf, kvt = kv[f], kv[t]
            gs = []  # (bus, MW at 1 p.u.) of shunt conductance, added only once the row is known to be finite
            if "ohm" in b:
                rr, xx, bch, gch = b["ohm"]
                zb = kvt * kvt / BASE_MVA
                row[BR_R], row[BR_X], row[BR_B] = rr / zb, xx / zb, bch * zb
                if abs(kvf - kvt) > 1e-6 * max(kvf, kvt):
                    row[TAP] = kvt / kvf
                    r.warn("line between buses of different base voltage: ratio of the bases as its tap",
                           key="line-kv", example=g.name(b["mrid"]))
                if b["status"] and gch:
                    gs += [(f, gch / 2 * kvf * kvf), (t, gch / 2 * kvt * kvt)]
                terms_kv = [(b["terms"][0], kvf), (b["terms"][1], kvt)]
                rates = self._rates(b["mrid"], terms_kv)
            elif "xf" in b:
                d1, d2 = b["xf"]
                tau1 = d1["ratio"] * d1["ratedU"] / kvf
                tau2 = d2["ratio"] * d2["ratedU"] / kvt
                z = sum((d["r"] + 1j * d["x"]) * BASE_MVA / d["ratedU"] ** 2 for d in (d1, d2))
                y = sum((d["g"] + 1j * d["b"]) * d["ratedU"] ** 2 / BASE_MVA for d in (d1, d2))
                z2 = z * tau2 * tau2
                row[BR_R], row[BR_X] = z2.real, z2.imag
                row[BR_B] = y.imag / (tau2 * tau2)
                row[TAP] = tau1 / tau2
                row[SHIFT] = PHASE_SIGN * (d1["angle"] - d2["angle"])
                if b["status"] and y.real:
                    gs.append((f, y.real / (tau1 * tau1) * BASE_MVA))
                rates = self._rates(b["mrid"], [(b["terms"][0], kvf), (b["terms"][1], kvt)])
                if rates[0] == 0:
                    rates = (min(d1["ratedS"], d2["ratedS"]) or 0.0, rates[1], rates[2])
            else:
                d = b["leg"]
                tau = d["ratio"] * d["ratedU"] / kvf
                row[BR_R] = d["r"] * BASE_MVA / d["ratedU"] ** 2
                row[BR_X] = d["x"] * BASE_MVA / d["ratedU"] ** 2
                row[BR_B] = d["b"] * d["ratedU"] ** 2 / BASE_MVA
                row[TAP] = tau
                row[SHIFT] = PHASE_SIGN * d["angle"]
                if b["status"] and d["g"]:
                    gs.append((f, d["g"] * d["ratedU"] ** 2 / (tau * tau)))
                rates = self._rates(b["mrid"], [(b["terms"][0], kvf)])
                if rates[0] == 0:
                    rates = (d["ratedS"] or 0.0, rates[1], rates[2])
            if abs(row[BR_R]) + abs(row[BR_X]) < 1e-6:
                r.warn("zero-impedance branch: x = 1e-4 p.u. used", key="zeroz", example=g.name(b["mrid"]))
                row[BR_X] = 1e-4
            row[RATE_A], row[RATE_B], row[RATE_C] = rates
            if not (np.isfinite(row).all() and all(np.isfinite(v) for _, v in gs)):  # a NaN stops every AC solve
                r.skip(b["cls"], "impedance, ratio, rating or conductance not finite", example=g.name(b["mrid"]))
                continue
            for i, v in gs:
                bus[i, GS] += v
            rows.append(row)
            kinds.append(b["kind"])
            mrids.append(b["mrid"])
        branch = np.array(rows) if rows else np.zeros((0, 13))
        return branch, kinds, mrids

    def _gen_rows(self, idx, bus, sv_vm):
        r = self.r
        rows, fuels, mrids, ids = [], [], [], []
        for u in self.gens:
            i = idx[u["node"]]
            row = np.zeros(21)
            row[GEN_BUS] = i + 1
            row[PG], row[QG] = u["pg"], u["qg"]
            row[QMAX], row[QMIN] = u["qmax"], u["qmin"]
            row[VG] = u["vg"] if u["reg"] else _sv_or_one(sv_vm[i])
            row[MBASE] = u["mbase"]
            row[GEN_STATUS] = 1.0 if u["status"] else 0.0
            row[PMAX], row[PMIN] = u["pmax"], u["pmin"]
            rows.append(row)
            fuels.append(u["fuel"])
            mrids.append(u["mrid"])
            ids.append(u["name"])
        gen = np.array(rows) if rows else np.zeros((0, 21))
        on = [k for k, u in enumerate(self.gens) if u["status"]]
        # PV buses: an in-service unit regulates; every unit at the bus shares the first regulating target
        target: dict[int, float] = {}
        for k in on:
            u = self.gens[k]
            i = idx[u["node"]]
            if u["reg"]:
                if i in target and abs(target[i] - u["vg"]) > 1e-4:
                    r.warn("units at one bus with different voltage targets: the first is used", key="vg-conflict",
                           example=u["name"])
                target.setdefault(i, u["vg"])
        for i, v in target.items():
            bus[i, BUS_TYPE] = PV
            bus[i, VM] = v
        for k, u in enumerate(self.gens):
            i = idx[u["node"]]
            if i in target:
                gen[k, VG] = target[i]
        if not on:
            r.warn("no in-service generator: the case has no slack", key="noslack")
            return gen, fuels, mrids, ids
        prio = [k for k in on if self.gens[k]["prio"] > 0]
        if prio:
            slack = min(prio, key=lambda k: (self.gens[k]["prio"], k))
            how = "lowest positive referencePriority"
        else:
            regs = [k for k in on if self.gens[k]["reg"]] or on
            slack = max(regs, key=lambda k: (gen[k, PMAX], -k))
            how = "largest in-service unit (no referencePriority set)"
        i = idx[self.gens[slack]["node"]]
        bus[i, BUS_TYPE] = REF
        if i not in target:
            v = _sv_or_one(sv_vm[i])
            gen[np.asarray(gen[:, GEN_BUS] == i + 1), VG] = v
            r.warn("the slack unit does not regulate voltage: its bus is held at the SV (or 1.0 p.u.) voltage",
                   key="slack-noreg", example=self.gens[slack]["name"])
        r.notes.append(f"slack: {self.gens[slack]['name']} ({how})")
        return gen, fuels, mrids, ids

    def _fill(self, values: list, idx: dict, branch: np.ndarray, passes: int = 50) -> list:
        """Give unset per-bus values the value of a neighbour across a branch (boundary and star buses)."""
        if all(v is not None for v in values) or branch.shape[0] == 0:
            return values
        f = branch[:, F_BUS].astype(int) - 1
        t = branch[:, T_BUS].astype(int) - 1
        for _ in range(passes):
            changed = False
            for a, b in zip(f, t, strict=True):
                if values[a] is None and values[b] is not None:
                    values[a] = values[b]
                    changed = True
                elif values[b] is None and values[a] is not None:
                    values[b] = values[a]
                    changed = True
            if not changed:
                break
        return values

    def _coordinates(self, order, idx, branch):
        g = self.g
        if not g.by_class.get("PositionPoint"):
            return None, None, False
        pts = g.back("PositionPoint.Location")
        sub_pts: dict[str, list[tuple[float, float]]] = defaultdict(list)
        own: set[str] = set()
        bad_crs = 0
        for loc in g.of("Location"):
            crs = g.get(g.get(loc, "Location.CoordinateSystem"), "CoordinateSystem.crsUrn") or ""
            if crs and not any(k in crs for k in ("4326", "WGS84", "CRS84")):
                bad_crs += 1
                continue
            psr = g.get(loc, "Location.PowerSystemResources")
            c = g.cls(psr)
            if c == "Substation":
                sub = psr
            elif c == "VoltageLevel":
                sub = g.get(psr, "VoltageLevel.Substation")
            else:
                sub = self.container_sub(g.get(psr, "Equipment.EquipmentContainer"))
            if not sub:
                continue
            xy = [(g.f(p, "PositionPoint.xPosition"), g.f(p, "PositionPoint.yPosition")) for p in pts.get(loc, [])]
            xy = [(x, y) for x, y in xy if np.isfinite(x) and np.isfinite(y)]
            if not xy:
                continue
            if c == "Substation":
                if sub not in own:
                    sub_pts[sub] = []
                    own.add(sub)
                sub_pts[sub] += xy
            elif sub not in own:
                sub_pts[sub] += xy
        if bad_crs:
            self.r.warn("GL locations in a non-WGS84 coordinate system ignored", key="crs", example=str(bad_crs))
        if not sub_pts:
            return None, None, False
        ll = {s: (float(np.mean([p[0] for p in v])), float(np.mean([p[1] for p in v]))) for s, v in sub_pts.items()}
        vals = self._fill([ll.get(self.node_meta[n]["sub"]) for n in order], idx, branch)
        missing = sum(v is None for v in vals)
        if missing:
            known = [v for v in vals if v is not None]
            mean = (float(np.mean([v[0] for v in known])), float(np.mean([v[1] for v in known])))
            self.r.warn("buses without GL coordinates placed at the centroid", key="nogl", example=str(missing))
            vals = [v if v is not None else mean for v in vals]
        return np.array([v[0] for v in vals]), np.array([v[1] for v in vals]), True
