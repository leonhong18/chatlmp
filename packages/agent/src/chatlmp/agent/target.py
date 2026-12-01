"""Targets: a case, optionally a snapshot, and an ordered list of edits, resolved into a session.

The edit vocabulary is the session's (`session.py`), validated here so an agent gets a precise error before
anything is solved: the operating-point ops of the UI, and the network ops that add, remove and set elements of the
case's `pypsa.Network` (`pypsa_model/edits.py`, docs/flexibility.md). Snapshots are case + edits stored by content
hash (docs/agents.md, "The model: targets, edits and snapshots").
"""
from __future__ import annotations

import json
import shlex
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import (BaseModel, BeforeValidator, ConfigDict, Field, PrivateAttr, ValidationError, create_model,
                      model_validator)

from .. import brand
from ..present.values import GROUP, value
from . import store
from .errors import AgentError, from_exception
from .hashing import FP_SCHEME, case_fingerprint, digest

# What a run stored before --case was required used when it named none (`runs` reads old records with it). It is not
# the case the UI opens: that is `cases.default_case()`, a plug-in's reconstructed grid once one is built, else none.
DEFAULT_CASE = "texas2k"
IMPEDANCE_PU = 1e6  # beyond this an impedance no longer factors: it is an outage, written as branch_status
BranchRef = int | str
Ref = int | str  # an element: its row (`gs_row`) or bus number when an integer, its name when a string


def _text(v):
    """Numbers given where a name is expected (`name=90001`, `ckt=1` in the shorthand) are names."""
    return str(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v


Text = Annotated[str, BeforeValidator(_text)]


# ---- the edit vocabulary --------------------------------------------------------------------------------
class _Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)  # NaN and ∞ are no one's edit


def _group_schema(s: dict) -> None:
    """The schema says what the validator takes: the {kind, id} object or its `kind:id` string."""
    obj = {k: s.pop(k) for k in list(s) if k not in ("title", "description")}
    s["anyOf"] = [obj, {"type": "string", "pattern": r"^(bus|area|zone|buses|system):.+$",
                        "description": "kind:id: bus:5001, area:7, zone:3, buses:1,2,3 or system:0"}]


class Group(BaseModel):
    """A transfer endpoint: a bus (external number), an area or zone (number), a list of bus numbers, or the whole
    system (`system:0`; areas, zones and the system are weighted by unit capacity or load)."""

    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, json_schema_extra=_group_schema)
    kind: Literal["bus", "area", "zone", "buses", "system"]
    id: int | str | list[int]

    @model_validator(mode="before")
    @classmethod
    def _shorthand(cls, v):
        """`"area:7"`, `"bus:5001"`, `"buses:1,2,3"`, `"system:0"` in JSON too, as on the command line."""
        if isinstance(v, str):
            parsed = _value(v.strip())
            if not isinstance(parsed, dict):
                raise ValueError(f"{v!r} is not a group: give kind:id (bus:5001, area:7, zone:3, buses:1,2,3, "
                                 "system:0) or {kind, id}")
            return parsed
        return v


class BranchStatus(_Edit):
    op: Literal["branch_status"]
    branch: BranchRef = Field(description="row index or from-to[-ckt] in bus numbers")
    on: bool | None = Field(None, description="omit to toggle")


class BranchRating(_Edit):
    op: Literal["branch_rating"]
    branch: BranchRef
    mva: float = Field(ge=0, description="the new rating (0 = unrated)")
    which: Literal["a", "b", "c"] = Field("a", description="rate A is the limit every tool enforces")


class BranchImpedance(_Edit):
    op: Literal["branch_impedance"]
    branch: BranchRef
    r: float | None = Field(None, ge=-IMPEDANCE_PU, le=IMPEDANCE_PU, description="series resistance, pu")
    x: float | None = Field(None, ge=-IMPEDANCE_PU, le=IMPEDANCE_PU, description="series reactance, pu")
    b: float | None = Field(None, ge=-IMPEDANCE_PU, le=IMPEDANCE_PU, description="total line charging, pu")
    x_scale: float | None = Field(None, gt=0, le=IMPEDANCE_PU, description="multiply the case reactance")


class ConstraintLimit(_Edit):
    op: Literal["constraint_limit"]
    mw: float = Field(ge=0)
    interface: str | None = Field(None, description="an interface of the case's imported monitored set")
    branch: BranchRef | None = Field(None, description="or a branch (sets its rate A)")


class LoadScale(_Edit):
    op: Literal["load_scale"]
    factor: float = Field(ge=0, le=3)
    area: int | None = None
    zone: int | None = None
    bus: int | None = Field(None, description="external bus number")

    @model_validator(mode="after")
    def _one_place(self):
        if sum(x is not None for x in (self.area, self.zone, self.bus)) > 1:
            raise ValueError("give at most one of area, zone or bus (none: every load in the case)")
        return self


class Transfer(_Edit):
    op: Literal["transfer"]
    source: Group
    sink: Group
    mw: float
    basis: Literal["gen", "load"] = "gen"


class GenP(_Edit):
    op: Literal["gen_p"]
    gen: Ref = Field(description="row index or name")
    mw: float


class GenV(_Edit):
    op: Literal["gen_v"]
    gen: Ref = Field(description="row index or name")
    pu: float


class GenStatus(_Edit):
    op: Literal["gen_status"]
    gen: Ref = Field(description="row index or name")
    on: bool | None = None


class Renewables(_Edit):
    op: Literal["renewables"]
    fraction: float = Field(ge=0, le=1)


class CostModel(_Edit):
    op: Literal["cost_model"]
    model: str = Field(description="a cost model of the case (`studio`, `case`, …), or the one `costs` defines")
    costs: dict[str, list[float]] | None = Field(
        None, description="the model's own table, unit name (the network payload's `gens` key) -> MATPOWER gencost "
                          "row ([2, startup, shutdown, n, c(n-1), …, c0] or [1, startup, shutdown, n, x1, y1, …]); "
                          "what a loaded cost file records. A unit it does not name keeps the network's own costs")
    file: str | None = Field(None, description="a JSON file holding that table, read where the edit is given (the "
                                               "command line or an MCP call's input) and recorded as `costs`")


# ---- network ops: add, remove and set elements of the case's pypsa.Network (docs/flexibility.md) --------------
class AddBus(_Edit):
    op: Literal["add_bus"]
    name: Text = Field(min_length=1, description="the new bus's name (its identity; a numeric name must equal number)")
    number: int = Field(description="its external bus number (unique)")
    kv: float = Field(gt=0, description="nominal kV")
    lon: float | None = Field(None, description="longitude (with lat), or give sub")
    lat: float | None = Field(None, description="latitude")
    sub: Ref | None = Field(None, description="a bus (number or name) to co-locate with: its station, place, area and zone")
    area: int | None = Field(None, description="area number (default: sub's, else the nearest bus's)")
    zone: int | None = Field(None, description="zone number (default: sub's, else the nearest bus's)")
    vmin: float | None = Field(None, description="lower voltage limit, pu (default 0.9)")
    vmax: float | None = Field(None, description="upper voltage limit, pu (default 1.1)")

    @model_validator(mode="after")
    def _placed(self):
        if self.sub is None and (self.lon is None or self.lat is None):
            raise ValueError("give lon and lat, or sub=<bus number> to put it at a station")
        return self


class AddBranch(_Edit):
    model_config = ConfigDict(extra="forbid", populate_by_name=True, allow_inf_nan=False)
    op: Literal["add_branch"]
    name: Text = Field(min_length=1, description="the new branch's name (its identity; not all digits)")
    from_: Ref = Field(alias="from", description="from bus (number or name)")
    to: Ref = Field(description="to bus (number or name)")
    x: float = Field(description="series reactance, pu on the system base (not 0)")
    r: float | None = Field(None, description="series resistance, pu (default 0)")
    b: float | None = Field(None, description="total charging susceptance, pu (default 0)")
    rate: float | None = Field(None, ge=0, description="rate A, MVA (default 0 = unrated)")
    rate_b: float | None = Field(None, ge=0)
    rate_c: float | None = Field(None, ge=0)
    tap: float | None = Field(None, ge=0, description="off-nominal ratio on the from side (0 = 1; a transformer)")
    shift: float | None = Field(None, description="phase shift, degrees (a transformer)")
    kind: Literal["line", "transformer"] | None = Field(None, description="default: a line between equal kV, else a "
                                                                          "transformer")
    ckt: Text | None = Field(None, description="circuit id (default: the lowest one free between the two buses)")
    on: bool | None = Field(None, description="in service (default true)")

    @model_validator(mode="after")
    def _x(self):
        if abs(self.x) < 1e-9:
            raise ValueError("x = 0 makes the DC model singular")
        return self


class AddGen(_Edit):
    op: Literal["add_gen"]
    name: Text = Field(min_length=1, description="the new unit's name (its identity; not all digits)")
    bus: Ref = Field(description="its bus (number or name)")
    pmax: float = Field(ge=0, description="maximum output, MW")
    pmin: float | None = Field(None, description="minimum output, MW (default 0)")
    p: float | None = Field(None, description="dispatch, MW (default pmin)")
    v: float | None = Field(None, description="voltage setpoint, pu (default 1.0)")
    qmax: float | None = Field(None, description="MVAr (default pmax/2)")
    qmin: float | None = Field(None, description="MVAr (default -qmax)")
    fuel: Text | None = Field(None, description="gas, coal, nuclear, wind, solar, hydro, oil, biomass, ... (default unknown)")
    cost: float | None = Field(None, description="marginal cost $/MWh (default: the studio fuel table)")
    c2: float | None = Field(None, description="quadratic cost coefficient, $/MW²h (default 0)")
    c0: float | None = Field(None, description="no-load cost, $/h (default 0)")
    storage: bool | None = Field(None, description="charges and discharges: pmin = -pmax (no state of charge is modelled)")
    on: bool | None = Field(None, description="in service (default true)")

    @model_validator(mode="after")
    def _limits(self):
        lo = -self.pmax if self.storage else (0.0 if self.pmin is None else self.pmin)
        if lo > self.pmax:
            raise ValueError(f"pmin ({lo:g}) is above pmax ({self.pmax:g})")
        if self.p is not None and not lo - 1e-9 <= self.p <= self.pmax + 1e-9:
            raise ValueError(f"p ({self.p:g}) is outside [pmin, pmax] = [{lo:g}, {self.pmax:g}]")
        return self


class AddLoad(_Edit):
    op: Literal["add_load"]
    name: Text = Field(min_length=1, description="the new load's name (its identity; not all digits)")
    bus: Ref = Field(description="its bus (number or name)")
    pd: float = Field(description="MW")
    qd: float | None = Field(None, description="MVAr (default: the bus's own power factor, else 0.2 × pd)")


def _one_element(model, verb: str):
    given = [k for k in ("bus", "branch", "gen", "load") if getattr(model, k) is not None]
    if len(given) != 1:
        raise ValueError(f"give exactly one of bus, branch, gen or load to {verb}")
    return given[0]


class Remove(_Edit):
    op: Literal["remove"]
    bus: Ref | None = Field(None, description="a bus (number or name): its branches, units, loads and shunts go too")
    branch: Ref | None = Field(None, description="a branch (row, name or from-to[-ckt])")
    gen: Ref | None = Field(None, description="a unit (row or name)")
    load: Ref | None = Field(None, description="a load (name, or the bus number of the bus's only load)")

    @model_validator(mode="after")
    def _one(self):
        _one_element(self, "remove")
        return self


def _set_model():
    from ..pypsa_model import vocab

    fields: dict = {"op": (Literal["set"], ...)}
    for k, d in (("bus", "a bus (number or name)"), ("branch", "a branch (row, name or from-to[-ckt])"),
                 ("gen", "a unit (row or name)"), ("load", "a load (name, or the bus number of its only load)")):
        fields[k] = (Ref | None, Field(None, description=d))
    seen: dict = {}
    for kind, attrs in vocab.ATTRS.items():
        for a, (pypsa_name, t, _w, desc) in attrs.items():
            seen.setdefault(a, (t, []))[1].append(f"{kind}: {desc}")
        for alias, ours in vocab.ALIASES[kind].items():
            seen.setdefault(alias, (attrs[ours][1], []))[1].append(f"{kind}: PyPSA's name for {ours}")
    for a, (t, descs) in seen.items():
        typ = Text if t is str else t
        fields[a] = (typ | None, Field(None, description="; ".join(descs)))

    def _check(self):
        kind = _one_element(self, "set")
        given = [a for a in seen if getattr(self, a) is not None]
        if not given:
            raise ValueError(f"give at least one {kind} attribute: {', '.join(vocab.ATTRS[kind])}")
        bad = [a for a in given if vocab.canonical(kind, a) is None]
        if bad:
            raise ValueError(f"{', '.join(bad)} not settable on a {kind}; {kind} attributes: "
                             f"{', '.join(list(vocab.ATTRS[kind]) + list(vocab.ALIASES[kind]))}")
        ours = [vocab.canonical(kind, a) for a in given]
        dup = sorted({a for a in ours if ours.count(a) > 1})
        if dup:
            raise ValueError(f"{', '.join(dup)} given twice (by our name and PyPSA's)")
        return self

    return create_model("Set", __base__=_Edit, __validators__={"_check": model_validator(mode="after")(_check)},
                        __doc__="Set attributes of one element (our names or PyPSA's; `chatlmp edits`).", **fields)


Set = _set_model()


class Reset(_Edit):
    op: Literal["reset"]


class RestoreBranches(_Edit):
    op: Literal["restore_branches"]


EDITS: dict[str, type[_Edit]] = {
    m.model_fields["op"].annotation.__args__[0]: m
    for m in (AddBus, AddBranch, AddGen, AddLoad, Remove, Set, BranchStatus, BranchRating, BranchImpedance,
              ConstraintLimit, LoadScale, Transfer, GenP, GenV, GenStatus, Renewables, CostModel, Reset, RestoreBranches)
}
EDIT_HELP = {
    "add_bus": "add a bus at a place or at a station (sub=<bus>)",
    "add_branch": "add a line or transformer between two buses (impedances per unit on the system base)",
    "add_gen": "add a generating unit (or storage, without state of charge) at a bus",
    "add_load": "add a load at a bus",
    "remove": "remove a bus (with everything connected to it), branch, unit or load",
    "set": "set attributes of one bus, branch, unit or load (our names or PyPSA's)",
    "branch_status": "open or close a branch",
    "branch_rating": "set a branch rating (rate A is enforced by every tool)",
    "branch_impedance": "set r, x, b or scale x (a new factorization)",
    "constraint_limit": "the limit of an imported interface, or a branch's rate A",
    "load_scale": "scale P and Q load in an area, zone, at a bus or everywhere; redispatched over online units by headroom",
    "transfer": "inject MW at a source group and withdraw it at a sink group (no unit limits)",
    "gen_p": "one unit's MW", "gen_v": "one unit's voltage setpoint (pu)", "gen_status": "start or trip a unit",
    "renewables": "wind and solar availability as a share of nameplate",
    "cost_model": "studio or case costs, or a table of your own (costs=, or file= with a JSON table)",
    "reset": "back to the case", "restore_branches": "close every branch opened by an edit",
}
EDIT_EXAMPLES = {
    "add_bus": "add_bus name='Pecos West 345' number=90001 kv=345 lon=-103.5 lat=31.4",
    "add_branch": "add_branch name=pecos-tie from=90001 to=1858 x=0.0083 r=0.0009 b=0.12 rate=1200",
    "add_gen": "add_gen name=my-ccgt bus=1858 pmax=500 pmin=150 fuel=gas cost=24.5",
    "add_load": "add_load name=dc-1 bus=1857 pd=120 qd=30",
    "remove": "remove branch=1855-1858-1",
    "set": "set gen=12 pmax=400 cost=22",
    "branch_status": "branch_status branch=1834 on=false",
    "branch_rating": "branch_rating branch=1834 mva=700",
    "branch_impedance": "branch_impedance branch=1834 x_scale=1.2",
    "constraint_limit": "constraint_limit branch=1834 mw=650",
    "load_scale": "load_scale area=7 factor=1.1",
    "transfer": "transfer source=area:7 sink=area:5 mw=500",
    "gen_p": "gen_p gen=12 mw=120", "gen_v": "gen_v gen=12 pu=1.02", "gen_status": "gen_status gen=12 on=false",
    "renewables": "renewables fraction=0.5", "cost_model": "cost_model model=case",
    "reset": "reset", "restore_branches": "restore_branches",
}
# Worked examples on Texas2k for the studio's inspector edits, each the op the UI sends (absolute values: the UI turns a
# percent pick into MW or MVA before it sends it). Branch 1834 is Mathis 115 – Sandia 115, rated 97.6 MVA; unit 12 is a
# 497.9 MW gas unit at Freeport (docs/flexibility.md, "The edit list").
EDIT_RECIPES = [
    {"task": "take a line out", "edit": "branch_status branch=1834 on=false"},
    {"task": "put it back in", "edit": "branch_status branch=1834 on=true"},
    {"task": "derate a line to 80% (rate A, MVA: 0.8 × 97.6)", "edit": "set branch=1834 rate=78.1"},
    {"task": "derate a unit to 80% of its capacity (Pmax, MW: 0.8 × 497.9)", "edit": "set gen=12 pmax=398.3"},
    {"task": "take a unit off", "edit": "gen_status gen=12 on=false"},
    {"task": "set a unit's minimum and energy cost", "edit": "set gen=12 pmin=150 cost=35"},
    {"task": "set one load's MW and MVAr", "edit": "set load=L2 pd=275 qd=55"},
]
# the PyPSA component call each op makes (operating-point ops change the session's working state, not the Network)
EDIT_PYPSA = {
    "add_bus": 'n.add("Bus", name, v_nom=kv, x=lon, y=lat, gs_number=number, gs_area, gs_zone, gs_sub)',
    "add_branch": 'n.add("Line" | "Transformer", name, bus0, bus1, r, x, b, s_nom, tap_ratio, phase_shift, active)',
    "add_gen": 'n.add("Generator", name, bus, p_nom, p_min_pu, p_max_pu, p_set, control="PV", marginal_cost, carrier, '
               'active, gs_qmin, gs_qmax, gs_vset, gs_c2, gs_c0)',
    "add_load": 'n.add("Load", name, bus, p_set=pd, q_set=qd)',
    "remove": "n.remove(class, name) (a bus: everything connected to it first)",
    "set": "an assignment on the static frame (see attributes)",
    "branch_rating": "set rate | rate_b | rate_c (s_nom, gs_rate_b, gs_rate_c)",
    "branch_impedance": "set r | x | b | x_scale (Line r, x ohm; Transformer r, x per unit on s_nom)",
    "constraint_limit": 'set rate (s_nom), or the interface rating in n.meta["gs"]',
}


def edits_view() -> list[dict]:
    from ..pypsa_model import vocab

    out = [{"op": op, "description": EDIT_HELP.get(op, ""), "example": f'--edit "{EDIT_EXAMPLES[op]}"',
            "pypsa": EDIT_PYPSA.get(op, "the session's operating point (no Network change)"),
            "schema": m.model_json_schema()} for op, m in EDITS.items()]
    out[[e["op"] for e in out].index("set")]["attributes"] = vocab.table()
    return out


_GROUP, _value = GROUP, value  # a shorthand value: a group `kind:id`, else JSON, else the text (present/values.py)


def _words(s: str) -> list[str]:
    """Shorthand words; quotes group a value with spaces (`name='Pecos West 345'`)."""
    try:
        return shlex.split(s)
    except ValueError:  # an unbalanced quote (an apostrophe in a name): plain words
        return s.split()


def parse_edit(e: str | dict, files: bool = False) -> dict:
    """An edit from JSON (`{"op": ...}`), from the shorthand `"<op> key=value …"`, or a dict. Validated. With
    `files`, a cost table's `file=` is read here, in the caller's directory, and recorded as `costs`; without, it is
    refused (the studio's edits never name a file on the server)."""
    if isinstance(e, str):
        s = e.strip()
        if s.startswith("{"):
            try:
                e = json.loads(s)
            except json.JSONDecodeError as ex:
                raise AgentError("invalid_input", f"edit is not valid JSON: {ex}", 'e.g. {"op": "gen_p", "gen": 3, "mw": 120}')
        else:
            if not s:
                raise AgentError("invalid_input", "an edit is empty", f"ops: {', '.join(EDITS)}")
            op, *kvs = _words(s)
            e = {"op": op}
            for kv in kvs:
                k, eq, v = kv.partition("=")
                if not eq:
                    raise AgentError("invalid_input", f"edit {s!r}: {kv!r} is not key=value",
                                     "e.g. --edit \"load_scale area=7 factor=1.1\"")
                e[k] = _value(v)
    if not isinstance(e, dict) or "op" not in e:
        raise AgentError("invalid_input", f"an edit needs an op: {e!r}", f"ops: {', '.join(EDITS)}")
    model = EDITS.get(e["op"])
    if model is None:
        raise AgentError("invalid_input", f"unknown edit op {e['op']!r}", f"ops: {', '.join(EDITS)} (`{brand.COMMAND} edits`)")
    try:
        out = model.model_validate(e).model_dump(exclude_none=True, mode="json", by_alias=True)
    except ValidationError as ex:  # the field names, never the whole schema (it reaches the API and the studio too)
        schema = model.model_json_schema()
        names = [k for k in schema.get("properties", {}) if k != "op"]
        required = [k for k in schema.get("required", []) if k != "op"]
        example = EDIT_EXAMPLES.get(e["op"])
        fix = (f"fields: {', '.join(names) or 'none'}" + (f" (required: {', '.join(required)})" if required else "")
               + (f"; e.g. --edit \"{example}\"" if example else "")
               + f" (`{brand.COMMAND} edits` has each field's meaning)")
        raise AgentError("invalid_input", f"edit {e['op']}: {_first_error(ex)}", fix) from None
    if "file" in out:
        if not files:
            raise AgentError("invalid_input", "edit cost_model: file= works only in an --edit on the command line "
                             "(or an MCP call's edits), not in an --edits-file list or the studio",
                             "send the table itself as costs: {unit name: gencost row}")
        out = _read_costs_file(out)
    return out


def _read_costs_file(op: dict) -> dict:
    """`cost_model … file=<json>`: the table read into `costs` (a job stores the table, not the path)."""
    from pathlib import Path

    path = Path(op.pop("file")).expanduser()
    fix = ('a JSON object of unit name -> MATPOWER gencost row, e.g. {"G1": [2, 0, 0, 3, 0.01, 40, 0]}; the studio\'s '
           "Copy as CLI writes one")
    try:
        table = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as ex:
        raise AgentError("invalid_input", f"edit cost_model: cannot read {str(path)!r} as a cost table: {ex}",
                         fix) from None
    if op.get("costs") is not None:
        raise AgentError("invalid_input", "edit cost_model: give costs or file, not both", fix)
    return parse_edit({**op, "costs": table})


def _has_file(e) -> bool:
    """Whether a target's edit (a dict, JSON or shorthand, not yet parsed) is a cost_model naming a file."""
    if isinstance(e, dict):
        return e.get("op") == "cost_model" and e.get("file") is not None
    s = str(e).strip()
    if s.startswith("{"):
        try:
            return _has_file(json.loads(s))
        except json.JSONDecodeError:
            return False
    w = _words(s)
    return bool(w) and w[0] == "cost_model" and any(x.startswith("file=") for x in w[1:])


def _first_error(ex: ValidationError) -> str:
    errs = ex.errors()
    return "; ".join(f"{'.'.join(map(str, x['loc'])) or 'input'}: {x['msg'].removeprefix('Value error, ')}"
                     for x in errs[:3])


# ---- resolving -------------------------------------------------------------------------------------------
class TargetIn(BaseModel):
    """Which network to act on. Shared by every network command."""

    case: str | None = Field(None, description="a case id (`cases list`); required unless a snapshot is given")
    snapshot: str | None = Field(None, description="a snapshot id: a saved case + edits")
    edits: list[dict | str] = Field(default_factory=list,
                                    description='edits applied in order after the snapshot\'s: {"op": …} objects or '
                                                '"<op> key=value …" strings (`chatlmp edits`)')
    edits_file: str | None = Field(None, exclude=True,
                                   description="a file of edits applied after the snapshot's and --edit's: a JSON "
                                               "list, or a patch from `compare --patch-out` (applied only to the "
                                               "state it was made for)")
    _patch: tuple | None = PrivateAttr(None)  # (patch document, how many edits it added) when edits_file is a patch

    @model_validator(mode="after")
    def _read_edits_file(self):
        # read here, in the caller's directory, so a job stores the edits themselves (as a tune stores its spec)
        if any(_has_file(e) for e in self.edits):  # a cost table's file: its table instead
            self.edits = [parse_edit(e, files=True) if _has_file(e) else e for e in self.edits]
        if self.edits_file:
            from .patch import read

            _not_a_folder(self.edits_file)
            added, doc = read(self.edits_file)
            self.edits = [*self.edits, *added]
            self._patch = None if doc is None else (doc, len(added))
        return self


def _not_a_folder(path: str) -> None:
    """An --edits-file that names a directory is refused as one (patch.read would call it missing)."""
    from pathlib import Path

    from .patch import FILE_HELP

    try:
        folder = Path(path).expanduser().is_dir()
    except (OSError, ValueError):  # a name the system refuses: the reader says there is no such file
        folder = False
    if folder:
        raise AgentError("invalid_input", f"edits file {path!r} is a directory, not a file",
                         f"name a file in it: --edits-file takes {FILE_HELP}")


@dataclass
class Resolved:
    case_id: str
    edits: list[dict]
    snapshot: str | None
    case_fp: str

    @property
    def key(self) -> dict:
        return {"case": self.case_id, "case_fp": self.case_fp, "edits": self.edits}

    @property
    def snapshot_id(self) -> str:
        return digest(self.key)


def no_case() -> AgentError:
    """A network command names its case: answering from a default (a synthetic grid) would look like an answer to
    whatever the agent asked about."""
    from ..cases import providers

    have = [p.id for p in providers() if p.available()[0]]
    return AgentError("invalid_input", "no case given: name one with --case (or give --snapshot)",
                      f"cases: {', '.join(have) or 'none built yet'} (`chatlmp cases list`); e.g. --case "
                      f"{have[0] if have else 'ieee118'}")


def load_case_checked(case_id: str):
    from ..cases import get_provider, load_case

    try:
        p = get_provider(case_id)
    except KeyError:
        from ..cases import providers

        raise AgentError("not_found", f"unknown case {case_id!r}",
                         f"cases: {', '.join(x.id for x in providers())} (`chatlmp cases list`)") from None
    ok, why = p.available()
    if not ok:
        raise AgentError("unavailable", f"case {case_id!r} is not available: {why}",
                         "build or fetch it first: `chatlmp doctor` lists what is missing and names the docs section "
                         "on getting each (a plug-in's case, in its package's guide; docs/data.md, docs/import.md)")
    try:
        return load_case(case_id)
    except Exception as e:
        raise from_exception(e) from None


def resolve(t: TargetIn | dict) -> Resolved:
    if isinstance(t, dict):
        t = TargetIn.model_validate(t)
    base: list[dict] = []
    case_id = t.case
    if t.snapshot:
        snap = store.load_snapshot(t.snapshot)
        if case_id and case_id != snap["case"]:
            raise AgentError("invalid_input", f"snapshot {t.snapshot} is of case {snap['case']!r}, not {case_id!r}",
                             "drop --case when you give --snapshot")
        case_id = snap["case"]
        base = list(snap["edits"])
    if not case_id:
        raise no_case()
    case = load_case_checked(case_id)
    if t.snapshot:
        fp = case_fingerprint(case)
        if snap.get("case_fp") and snap["case_fp"] != fp:
            fix = "re-create the snapshot from its edits (`chatlmp snapshot show`) on the current case"
            if snap.get("fp_scheme") != FP_SCHEME:
                raise AgentError("unavailable", f"snapshot {t.snapshot} predates this release: the fingerprint scheme "
                                 "changed in this release (a case is now fingerprinted as its pypsa Network), so its "
                                 f"fingerprint {snap['case_fp']} matches no case", fix)
            raise AgentError("unavailable", f"snapshot {t.snapshot} was made on another build of {case_id!r} "
                             f"(fingerprint {snap['case_fp']}, now {fp})", fix)
    edits = base + [parse_edit(e) for e in t.edits]
    r = Resolved(case_id, edits, t.snapshot, case_fingerprint(case))
    if t._patch is not None:  # a patch goes only on the state it was made for
        from .patch import check

        doc, n = t._patch
        check(doc, Resolved(case_id, edits[: len(edits) - n], t.snapshot, r.case_fp))
    return r


# Sessions built for a target are kept (a long-lived MCP server reuses factorizations); each solve starts AC
# from the case voltages, so the answer never depends on what was solved before.
_SESSIONS: OrderedDict = OrderedDict()  # key -> (case id, session)
_LOCK = threading.Lock()


def _drop_sessions(case_id: str) -> None:
    """The case was rebuilt on disk (`cases.on_stale`): its sessions hold the old network."""
    with _LOCK:
        for k in [k for k, (cid, _) in _SESSIONS.items() if cid == case_id]:
            del _SESSIONS[k]


_WATCHING: list = []


def session_for(r: Resolved, fresh: bool = False):
    from ..session import Session

    from .ops import approx_key

    key = digest({**r.key, "approx": approx_key()}, 24)  # a session is built with the defaults of its time
    with _LOCK:
        if not fresh and key in _SESSIONS:
            _SESSIONS.move_to_end(key)
            return _SESSIONS[key][1]
    if not _WATCHING:
        from ..cases import on_stale

        on_stale(_drop_sessions)
        _WATCHING.append(True)
    s = Session(r.case_id)
    s.approx.ac_warm_start = False
    for i, e in enumerate(r.edits):
        try:
            s.apply(e)
        except AgentError:
            raise
        except Exception as ex:
            err = from_exception(ex)
            err.message = f"edit {i + 1} ({e['op']}): {err.message}"
            err.details = {"edit": e, **err.details}
            raise err from None
    s.history.clear()  # an agent session's history starts at its target
    with _LOCK:
        _SESSIONS[key] = (r.case_id, s)
        while len(_SESSIONS) > 6:
            _SESSIONS.popitem(last=False)
    return s


def make_snapshot(r: Resolved, label: str | None = None) -> dict:
    doc = {"id": r.snapshot_id, "case": r.case_id, "case_fp": r.case_fp, "fp_scheme": FP_SCHEME, "edits": r.edits,
           "label": label, "created": time.time(), "parent": r.snapshot}
    return store.save_snapshot(doc)


def snapshot_staleness(doc: dict, current: dict | None = None) -> str | None:
    """Why a stored snapshot no longer opens (None when it does): "fingerprint scheme changed" for one stored before this
    release, "case rebuilt" when the case's fingerprint moved, "case unavailable". `current` caches fingerprints by
    case id across a listing."""
    if doc.get("fp_scheme") != FP_SCHEME:
        return "fingerprint scheme changed"
    current = {} if current is None else current
    cid = doc.get("case")
    if cid not in current:
        try:
            current[cid] = case_fingerprint(load_case_checked(cid))
        except AgentError:
            current[cid] = None
    if current[cid] is None:
        return "case unavailable"
    return None if doc.get("case_fp") in (None, current[cid]) else "case rebuilt"
