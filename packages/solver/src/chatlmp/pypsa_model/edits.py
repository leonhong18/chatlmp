"""Edits on a `pypsa.Network`: each op is one component-API call plus the steps that undo it (docs/flexibility.md).

`apply(n, op)` changes the network in place through PyPSA's component API (`n.add`, `n.remove`, an assignment on a
static frame) and returns a `Change`: a label, the steps that undo it (`revert`), what was added and removed, and the
operating-point changes (`state`) the session applies to its working state. Every check runs before anything is
touched, so an op either applies whole or raises an `AgentError` with a `fix` and leaves the network as it was; should
PyPSA itself raise part way through an op, `apply` undoes the steps already taken before the error propagates.

Undo is exact: an add is undone by removing the rows, the columns the add created and the dtypes it widened; a
remove by putting the saved rows (static and dynamic) back at their positions; an assignment by assigning the old
values back. `tests/test_flex_edits.py` replays logs and undo stacks and compares the frames bit for bit.

The network ops are `add_bus`, `add_branch`, `add_gen`, `add_load`, `remove`, `set` and the three older ones that
are now `set` underneath (`branch_rating`, `branch_impedance`, `constraint_limit`). The operating-point ops
(`branch_status`, `gen_p`, `load_scale`, ...) are the session's (`session.py`): they never touch the network.
"""
from __future__ import annotations

import json
import math
import warnings
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from ..base.errors import AgentError
from . import refs, vocab
from .build import base_mva, set_branch_impedance, set_branch_rating

NETWORK_OPS = frozenset({"add_bus", "add_branch", "add_gen", "add_load", "remove", "set", "branch_rating",
                         "branch_impedance", "constraint_limit"})
ADD_CLASS = {"add_bus": "Bus", "add_gen": "Generator", "add_load": "Load"}
KIND_OF = {"Bus": "bus", "Line": "branch", "Transformer": "branch", "Generator": "gen", "Load": "load",
           "ShuntImpedance": "shunt", "StorageUnit": "storage", "Store": "store", "Link": "link"}
USER_TIER, USER_SOURCE = "user", "user-edit"
X_MIN = 1e-9  # |x| below this (pu) makes the DC model singular

# ops whose change is ratings only: the session keeps its topology and factorization
RATING_ATTRS = frozenset({"rate", "rate_b", "rate_c"})
COST_ATTRS = frozenset({"cost", "c2", "c0"})
IMPEDANCE_ATTRS = frozenset({"r", "x", "b", "r_ohm", "x_ohm", "x_scale", "tap", "shift", "kv"})


@dataclass
class Change:
    """What one op did to a network."""

    op: dict
    label: str
    undo: list = field(default_factory=list)  # steps, undone last-first by `revert`
    added: dict = field(default_factory=dict)  # kind -> [names]
    removed: dict = field(default_factory=dict)
    state: dict = field(default_factory=dict)  # kind -> name -> {attr: value}: the operating point's part of the op
    kind: str = "state"  # structure | impedance | rating | cost | attribute | state

    @property
    def changed(self) -> bool:
        """Whether the network itself changed (a pure operating-point `set` does not)."""
        return bool(self.undo)

    @property
    def structural(self) -> bool:
        return bool(self.added or self.removed)


def touches_network(op: dict) -> bool:
    """Whether `op` may change the network (as opposed to only the session's operating point)."""
    kind = op.get("op")
    if kind != "set":
        return kind in NETWORK_OPS
    el = _element_kind(op, "set")
    return any(vocab.where(el, a) != "state" for a in _set_attrs(op, el))


def apply(n, op: dict, base=None) -> Change:
    """Apply one network op to `n` in place. `base` is the case's own network, which `x_scale` is relative to. On any
    error `n` is as it was."""
    undo: list = []
    try:
        return _apply(n, op, base, undo)
    except Exception:
        for step in reversed(undo):
            _undo_step(n, step)
        raise


def _apply(n, op: dict, base, undo: list) -> Change:
    kind = op.get("op")
    if kind == "add_bus":
        return _add_bus(n, op, undo)
    if kind == "add_branch":
        return _add_branch(n, op, undo)
    if kind == "add_gen":
        return _add_gen(n, op, undo)
    if kind == "add_load":
        return _add_load(n, op, undo)
    if kind == "remove":
        return _remove(n, op, undo)
    if kind == "set":
        return _set(n, op, base, undo)
    if kind == "branch_rating":
        which = str(op.get("which", "a")).lower()
        attr = {"a": "rate", "b": "rate_b", "c": "rate_c"}.get(which)
        if attr is None:
            raise AgentError("invalid_input", f"branch_rating: which must be a, b or c, not {which!r}")
        ch = _set(n, {"op": "set", "branch": op["branch"], attr: op["mva"]}, base, undo)
        comp, name = refs.resolve(n, "branch", op["branch"])
        ch.op, ch.label = op, f"Rate {refs.label(n, comp, name)} → {float(op['mva']):.0f} MVA"
        return ch
    if kind == "branch_impedance":
        fields = {k: op[k] for k in ("r", "x", "b", "x_scale") if op.get(k) is not None}
        if not fields:
            raise AgentError("invalid_input", "branch_impedance: give r, x, b or x_scale",
                             'e.g. --edit "branch_impedance branch=1834 x_scale=1.2"')
        ch = _set(n, {"op": "set", "branch": op["branch"], **fields}, base, undo)
        comp, name = refs.resolve(n, "branch", op["branch"])
        ch.op, ch.label = op, f"Impedance {refs.label(n, comp, name)}: x = {_x_pu(n, comp, name):.5f} pu"
        return ch
    if kind == "constraint_limit":
        return _constraint_limit(n, op, base, undo)
    raise AgentError("invalid_input", f"{kind!r} is not a network op", f"network ops: {', '.join(sorted(NETWORK_OPS))}")


def revert(n, change: Change) -> None:
    """Undo `change` (the last op applied to `n`, or one whose later ops are already undone)."""
    for step in reversed(change.undo):
        _undo_step(n, step)


# ---- primitive steps ---------------------------------------------------------------------------------------------
def _undo_step(n, step: tuple) -> None:
    what = step[0]
    if what == "put":  # assign old values back
        _, comp, name, old = step
        df = n.c[comp].static
        for col, v in old.items():
            df.at[name, col] = v
    elif what == "dropcols":
        _, comp, cols = step
        if cols:
            n.c[comp].static = n.c[comp].static.drop(columns=cols)
    elif what == "dtypes":
        _, comp, dtypes = step
        df = n.c[comp].static
        cast = {c: t for c, t in dtypes.items() if c in df.columns and df[c].dtype != t}
        if cast:
            n.c[comp].static = df.astype(cast)
    elif what == "drop":  # undo of an add
        _, comp, names = step
        n.remove(comp, names)
    elif what == "restore":  # undo of a remove: the rows back at their positions, dynamic columns too
        _, comp, rows, index, dtypes, dyn = step
        cur = n.c[comp].static
        rows = rows[~rows.index.isin(cur.index)]  # rows a remove that raised left in place stay as they are
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", FutureWarning)
            full = pd.concat([cur, rows]).reindex(index)
        cast = {c: t for c, t in dtypes.items() if c in full.columns and full[c].dtype != t}
        n.c[comp].static = full.astype(cast) if cast else full
        for attr, (saved, columns) in dyn.items():
            d = n.c[comp].dynamic[attr]
            saved = saved.loc[:, ~saved.columns.isin(d.columns)]
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", FutureWarning)
                n.c[comp].dynamic[attr] = pd.concat([d, saved], axis=1).reindex(columns=columns)
    elif what == "meta":
        n.meta = step[1]
    else:  # pragma: no cover - a step this module never records
        raise AssertionError(what)


def _assign(n, comp: str, name: str, values: dict, undo: list) -> None:
    """Assign attributes of one element, recording the old values (and any column the assignment creates)."""
    df = n.c[comp].static
    old = {c: df.at[name, c] for c in values if c in df.columns}
    new = [c for c in values if c not in df.columns]
    if new:
        undo.append(("dtypes", comp, df.dtypes.to_dict()))
        undo.append(("dropcols", comp, new))
    undo.append(("put", comp, name, old))
    for c, v in values.items():
        if c in df.columns:
            v = _cast(v, df[c].dtype)
        df.at[name, c] = v


def _cast(v, dtype):
    if dtype.kind == "b":
        return bool(v)
    if dtype.kind in "iu":
        return int(v)
    if dtype.kind == "f":
        return float(v)
    return v


def _add(n, comp: str, name: str, attrs: dict, undo: list) -> None:
    """`n.add` one element. Every `gs_` column the class already has gets a value of its own type, so no column
    changes type for the others; tier and source columns say the element is the user's."""
    df = n.c[comp].static
    dtypes = df.dtypes.to_dict()
    cols = list(df.columns)
    fill = {c: _fill(c, df[c].dtype, name) for c in cols if c.startswith("gs_") and c not in attrs}
    n.add(comp, name, **fill, **attrs)
    created = [c for c in n.c[comp].static.columns if c not in cols]
    undo.append(("dtypes", comp, dtypes))
    undo.append(("dropcols", comp, created))
    undo.append(("drop", comp, [name]))


def _fill(col: str, dtype, name: str):
    if col == "gs_row":
        return np.nan  # no row in the case's tables: reached by name
    if col == "gs_name":
        return name
    if "tier" in col and dtype == object:
        return USER_TIER
    if ("src" in col or "source" in col) and dtype == object:
        return USER_SOURCE
    if dtype.kind == "b":
        return False
    if dtype.kind in "iu":
        return 0
    if dtype.kind == "f":
        return {"gs_vm": 1.0, "gs_va": 0.0, "gs_angmin": -360.0, "gs_angmax": 360.0}.get(
            col, 0.0 if col.startswith(("gs_mp_", "gs_rate_")) else np.nan)
    return ""


def _remove_rows(n, comp: str, names: list[str], undo: list) -> None:
    df = n.c[comp].static
    rows = df.loc[names].copy()
    dyn = {}
    for attr, d in n.c[comp].dynamic.items():
        cols = [c for c in names if c in d.columns]
        if cols:
            dyn[attr] = (d[cols].copy(), d.columns)
    undo.append(("restore", comp, rows, df.index, df.dtypes.to_dict(), dyn))
    n.remove(comp, names)


# ---- validation helpers ------------------------------------------------------------------------------------------
def _num(op: dict, key: str, default=None, *, required: bool = False) -> float | None:
    v = op.get(key, default)
    if v is None:
        if required:
            raise AgentError("invalid_input", f"{op.get('op')}: {key} is required")
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise AgentError("invalid_input", f"{op.get('op')}: {key} must be a number, not {v!r}") from None
    if not math.isfinite(x):
        raise AgentError("invalid_input", f"{op.get('op')}: {key} must be finite")
    return x


def _new_name(n, op: dict, kind: str, stem: str) -> str:
    name = op.get("name")
    if not isinstance(name, str) or not name.strip():
        raise AgentError("invalid_input", f"{op['op']}: name is required (the element's identity)",
                         f'e.g. name={refs.free_name(n, kind, stem)}')
    name = name.strip()
    if kind != "bus" and refs._digits(name):
        raise AgentError("invalid_input", f"{op['op']}: name {name!r} is all digits, which reads as a row or bus number",
                         f"name={refs.free_name(n, kind, stem)}")
    if refs.taken(n, kind, name):
        raise AgentError("invalid_input", f"{op['op']}: a {kind} named {name!r} already exists",
                         f"name={refs.free_name(n, kind, name)}", {"taken": name})
    return name


def _location(n, op: dict) -> tuple:
    """(lon, lat, area, zone, sub) of a new bus: its own, or those of the bus `sub` names (co-located)."""
    sub = op.get("sub")
    B = n.buses
    if sub is not None:
        at = refs.resolve(n, "bus", sub)[1]
        lon, lat = float(B.at[at, "x"]), float(B.at[at, "y"])
        area = int(B.at[at, "gs_area"]) if "gs_area" in B.columns else 1
        zone = int(B.at[at, "gs_zone"]) if "gs_zone" in B.columns else 1
        site = int(B.at[at, "gs_sub"]) if "gs_sub" in B.columns else None
    else:
        lon, lat = _num(op, "lon"), _num(op, "lat")
        if lon is None or lat is None:
            raise AgentError("invalid_input", "add_bus: give lon and lat, or sub=<bus number> to put it at a station",
                             "e.g. --edit \"add_bus name=new-345 number=90001 kv=345 sub=5001\"")
        area = zone = 1
        if len(B):  # the nearest bus's area and zone
            d = (B["x"].to_numpy(float) - lon) ** 2 + (B["y"].to_numpy(float) - lat) ** 2
            near = B.index[int(np.nanargmin(d))] if np.isfinite(d).any() else None
            if near is not None:
                area = int(B.at[near, "gs_area"]) if "gs_area" in B.columns else 1
                zone = int(B.at[near, "gs_zone"]) if "gs_zone" in B.columns else 1
        site = int(B["gs_sub"].max()) + 1 if "gs_sub" in B.columns and len(B) else None
    lon = _num(op, "lon", lon)
    lat = _num(op, "lat", lat)
    if op.get("area") is not None:
        area = int(op["area"])
    if op.get("zone") is not None:
        zone = int(op["zone"])
    return lon, lat, area, zone, site


# ---- adds ---------------------------------------------------------------------------------------------------------
def _add_bus(n, op: dict, undo: list) -> Change:
    name = _new_name(n, op, "bus", f"bus-{refs.free_bus_number(n)}")
    try:
        number = int(op["number"])
    except (KeyError, TypeError, ValueError):
        raise AgentError("invalid_input", "add_bus: number (the external bus number) is required",
                         f"number={refs.free_bus_number(n)}") from None
    if refs.bus_by_number(n, number) is not None:
        raise AgentError("invalid_input", f"add_bus: bus number {number} is taken", f"number={refs.free_bus_number(n, number)}",
                         {"taken": number})
    if refs._digits(name) and int(name) != number:
        raise AgentError("invalid_input", f"add_bus: a numeric name must be the bus number ({name!r} vs {number})",
                         f"name={number}, or a name with letters")
    kv = _num(op, "kv", required=True)
    if not kv > 0:
        raise AgentError("invalid_input", "add_bus: kv must be > 0")
    vmin, vmax = _num(op, "vmin", 0.9), _num(op, "vmax", 1.1)
    if not vmin < vmax:
        raise AgentError("invalid_input", f"add_bus: vmin ({vmin}) must be below vmax ({vmax})")
    lon, lat, area, zone, site = _location(n, op)
    attrs = dict(v_nom=kv, x=lon, y=lat, carrier="AC", v_mag_pu_set=1.0, v_mag_pu_min=vmin, v_mag_pu_max=vmax,
                 control="PQ", gs_number=number, gs_name=name, gs_type=1, gs_area=area, gs_zone=zone,
                 gs_tier=USER_TIER, gs_source=USER_SOURCE)
    if site is not None:
        attrs["gs_sub"] = site
    _add(n, "Bus", name, attrs, undo)
    where = f" at {refs.bus_label(n, refs.resolve(n, 'bus', op['sub'])[1])}" if op.get("sub") is not None else ""
    return Change(op, f"Add bus {name} ({number}, {kv:g} kV){where}", undo, added={"bus": [name]}, kind="structure")


def _branch_kind(n, op: dict, b0: str, b1: str) -> str:
    tap, shift = _num(op, "tap", 0.0), _num(op, "shift", 0.0)
    kind = op.get("kind")
    if kind not in (None, "line", "transformer"):
        raise AgentError("invalid_input", f"add_branch: kind must be line or transformer, not {kind!r}")
    if kind is None:
        same_kv = float(n.buses.at[b0, "v_nom"]) == float(n.buses.at[b1, "v_nom"])
        kind = "line" if same_kv and tap in (0.0, 1.0) and shift == 0.0 else "transformer"
    elif kind == "line" and (tap not in (0.0, 1.0) or shift != 0.0):
        raise AgentError("invalid_input", "add_branch: a line has no tap or phase shift", "kind=transformer")
    return kind


def _add_branch(n, op: dict, undo: list) -> Change:
    b0 = refs.resolve(n, "bus", op.get("from"))[1]
    b1 = refs.resolve(n, "bus", op.get("to"))[1]
    if b0 == b1:
        raise AgentError("invalid_input", "add_branch: from and to are the same bus")
    nums = refs.bus_numbers(n)
    ckt = str(op.get("ckt") or _free_ckt(n, b0, b1))
    name = _new_name(n, op, "branch", f"{nums.get(b0, b0)}-{nums.get(b1, b1)}-{ckt}")
    x = _num(op, "x", required=True)
    if abs(x) < X_MIN:
        raise AgentError("invalid_input", "add_branch: x = 0 makes the DC model singular", "give the series reactance "
                         "in pu on the system base, e.g. x=0.01")
    r, b = _num(op, "r", 0.0), _num(op, "b", 0.0)
    rate = _num(op, "rate", 0.0)
    rate_b, rate_c = _num(op, "rate_b", 0.0), _num(op, "rate_c", 0.0)
    if min(rate, rate_b, rate_c) < 0:
        raise AgentError("invalid_input", "add_branch: ratings are MVA ≥ 0 (0 means unrated)")
    tap, shift = _num(op, "tap", 0.0), _num(op, "shift", 0.0)
    if tap < 0:
        raise AgentError("invalid_input", "add_branch: tap must be ≥ 0 (0 means 1)")
    kind = _branch_kind(n, op, b0, b1)
    on = bool(op.get("on", True))
    base = base_mva(n)
    common = dict(bus0=b0, bus1=b1, s_nom_extendable=not rate > 0, active=on, gs_ckt=ckt, gs_rate_b=rate_b,
                  gs_rate_c=rate_c, gs_angmin=-360.0, gs_angmax=360.0, gs_tier=USER_TIER, gs_source=USER_SOURCE)
    if kind == "line":
        zb = float(n.buses.at[b0, "v_nom"]) ** 2 / base
        _add(n, "Line", name, dict(r=r * zb, x=x * zb, b=b / zb, s_nom=rate if rate > 0 else 0.0, carrier="AC",
                                   gs_tap_one=tap == 1.0, **common), undo)
        comp, word = "Line", "line"
    else:
        sb = rate if rate > 0 else base
        k = sb / base
        _add(n, "Transformer", name, dict(r=r * k, x=x * k, b=b / k, s_nom=sb, tap_ratio=tap if tap > 0 else 1.0,
                                          tap_side=0, phase_shift=shift, model="pi", gs_tap_unset=tap == 0.0,
                                          gs_line=False, **common), undo)
        comp, word = "Transformer", "transformer"
    rating = f"{rate:.0f} MVA" if rate > 0 else "unrated"
    state = "" if on else ", open"
    return Change(op, f"Add {word} {refs.label(n, comp, name)} (x {x:g} pu, {rating}{state})", undo,
                  added={"branch": [name]}, kind="structure")


def _free_ckt(n, b0: str, b1: str) -> str:
    """The lowest circuit id no branch between these two buses has, so `from-to-ckt` stays a unique reference."""
    used = set()
    for comp in ("Line", "Transformer"):
        df = n.c[comp].static
        if len(df) and "gs_ckt" in df.columns:
            sel = ((df["bus0"] == b0) & (df["bus1"] == b1)) | ((df["bus0"] == b1) & (df["bus1"] == b0))
            used |= {str(c).strip() for c in df.loc[sel, "gs_ckt"]}
    k = 1
    while str(k) in used:
        k += 1
    return str(k)


def _gen_cost(fuel: str, pmax: float, salt: str) -> float:
    from ..model.costs import normalize_fuel, studio_marginal_cost

    return studio_marginal_cost(normalize_fuel(fuel), pmax, salt)


def _add_gen(n, op: dict, undo: list) -> Change:
    bus = refs.resolve(n, "bus", op.get("bus"))[1]
    name = _new_name(n, op, "gen", f"{refs.bus_numbers(n).get(bus, bus)}-new")
    pmax = _num(op, "pmax", required=True)
    if pmax < 0:
        raise AgentError("invalid_input", "add_gen: pmax must be ≥ 0 (storage: pmax > 0 and storage=true)")
    storage = bool(op.get("storage", False))
    pmin = -pmax if storage else _num(op, "pmin", 0.0)
    if pmin > pmax:
        raise AgentError("invalid_input", f"add_gen: pmin ({pmin:g}) is above pmax ({pmax:g})", f"pmin={min(pmin, pmax):g}")
    p = _num(op, "p", 0.0 if storage else pmin)
    if not pmin - 1e-9 <= p <= pmax + 1e-9:
        raise AgentError("invalid_input", f"add_gen: p ({p:g}) is outside [pmin, pmax] = [{pmin:g}, {pmax:g}]",
                         f"p={min(max(p, pmin), pmax):g}")
    v = _num(op, "v", 1.0)
    if not 0.5 <= v <= 1.5:
        raise AgentError("invalid_input", f"add_gen: v ({v:g} pu) is not a voltage setpoint", "v=1.0")
    qmax = _num(op, "qmax", 0.5 * pmax)
    qmin = _num(op, "qmin", -qmax)
    if qmin > qmax:
        raise AgentError("invalid_input", f"add_gen: qmin ({qmin:g}) is above qmax ({qmax:g})")
    fuel = str(op.get("fuel") or ("storage" if storage else "unknown"))
    cost = _num(op, "cost")
    if cost is None:
        cost = _gen_cost(fuel, pmax, f"{bus}:{name}")
    c2, c0 = _num(op, "c2", 0.0), _num(op, "c0", 0.0)
    on = bool(op.get("on", True))
    p_nom = abs(pmax) if pmax != 0 else abs(pmin)
    G = n.generators
    attrs = dict(bus=bus, control="PV", p_nom=p_nom, p_max_pu=pmax / p_nom if p_nom > 0 else 1.0,
                 p_min_pu=pmin / p_nom if p_nom > 0 else 0.0, p_set=p, q_set=0.0, marginal_cost=cost, carrier=fuel,
                 active=on, gs_vset=v, gs_qmax=qmax, gs_qmin=qmin, gs_mbase=base_mva(n), gs_c2=c2, gs_c0=c0,
                 gs_gencost="", gs_tier=USER_TIER, gs_source=USER_SOURCE)
    if "gs_pmax_nameplate" in G.columns:
        attrs["gs_pmax_nameplate"] = pmax
    if storage:
        attrs["gs_storage"] = True
    for model, col in ((n.meta.get("gs") or {}).get("cost_models") or {}).items():
        if col:  # another cost model's column: the same polynomial, so switching models keeps the unit priced
            attrs[col] = json.dumps([2.0, 0.0, 0.0, 3.0, c2, cost, c0])
    B = n.buses
    others = G.index[G["bus"] == bus]
    bus_attrs = {}
    if "gs_type" in B.columns and int(B.at[bus, "gs_type"]) == 1:
        bus_attrs["gs_type"] = 2  # a regulating unit makes a load bus a PV bus (MATPOWER's convention)
    if not len(others):
        bus_attrs["v_mag_pu_set"] = v
    if bus_attrs:
        _assign(n, "Bus", bus, bus_attrs, undo)
    _add(n, "Generator", name, attrs, undo)
    what = f"{pmax:g} MW {fuel}" + (" storage (charge and discharge, no state of charge)" if storage else "")
    return Change(op, f"Add unit {name} at {refs.bus_label(n, bus)}, {what}{'' if on else ', off'}", undo,
                  added={"gen": [name]}, kind="structure")


def _add_load(n, op: dict, undo: list) -> Change:
    bus = refs.resolve(n, "bus", op.get("bus"))[1]
    name = _new_name(n, op, "load", f"L{refs.bus_numbers(n).get(bus, bus)}-new")
    pd_ = _num(op, "pd", required=True)
    qd = _num(op, "qd")
    if qd is None:  # the bus's own power factor, else 0.2 MVAr per MW
        Ld = n.loads[(n.loads["bus"] == bus) & n.loads["active"]]
        p = float(Ld["p_set"].sum())
        qd = pd_ * float(Ld["q_set"].sum()) / p if p != 0 else 0.2 * pd_
    _add(n, "Load", name, dict(bus=bus, p_set=pd_, q_set=qd, gs_tier=USER_TIER, gs_source=USER_SOURCE), undo)
    return Change(op, f"Add load {name} at {refs.bus_label(n, bus)}, {pd_:g} MW", undo, added={"load": [name]},
                  kind="structure")


# ---- remove -------------------------------------------------------------------------------------------------------
def _element_kind(op: dict, verb: str) -> str:
    given = [k for k in vocab.KINDS if op.get(k) is not None]
    if len(given) != 1:
        raise AgentError("invalid_input", f"{verb}: give exactly one of bus, branch, gen or load",
                         f'e.g. --edit "{verb} gen=12{" pmax=400" if verb == "set" else ""}"')
    return given[0]


def _attached(n, bus: str) -> list[tuple[str, list[str]]]:
    """Every element connected to `bus`, by component class (branches first)."""
    out = []
    for comp in ("Line", "Transformer", "Link", "Generator", "StorageUnit", "Store", "Load", "ShuntImpedance"):
        df = n.c[comp].static
        if not len(df):
            continue
        hit = np.zeros(len(df), dtype=bool)
        for col in ("bus", "bus0", "bus1"):
            if col in df.columns:
                hit |= (df[col] == bus).to_numpy()
        if hit.any():
            out.append((comp, df.index[hit].tolist()))
    return out


def _remove(n, op: dict, undo: list) -> Change:
    kind = _element_kind(op, "remove")
    comp, name = refs.resolve(n, kind, op[kind])
    if comp != "Bus":
        lab = refs.label(n, comp, name)
        _remove_rows(n, comp, [name], undo)
        return Change(op, f"Remove {lab}", undo, removed={kind: [name]}, kind="structure")
    lab = refs.bus_label(n, name)
    removed: dict = {}
    counts = {"branch": 0, "gen": 0, "load": 0, "other": 0}
    load_mw = 0.0
    for c, names in _attached(n, name):
        if c == "Load":
            Ld = n.loads.loc[names]
            load_mw += float(Ld["p_set"][Ld["active"]].sum())
        _remove_rows(n, c, names, undo)
        k = KIND_OF.get(c, c.lower())
        removed.setdefault(k, []).extend(names)
        counts[k if k in counts else "other"] += len(names)
    _remove_rows(n, "Bus", [name], undo)
    removed.setdefault("bus", []).append(name)
    parts = [f"{counts['branch']} branch{'es' if counts['branch'] != 1 else ''}"] if counts["branch"] else []
    if counts["gen"]:
        parts.append(f"{counts['gen']} unit{'s' if counts['gen'] != 1 else ''}")
    if counts["load"]:
        parts.append(f"{load_mw:.0f} MW")
    tail = f": {', '.join(parts)}" if parts else ""
    return Change(op, f"Remove bus {lab}{tail}", undo, removed=removed, kind="structure")


# ---- set ----------------------------------------------------------------------------------------------------------
def _set_attrs(op: dict, kind: str) -> dict:
    """The attributes a `set` gives, by our names, with each checked against the element kind."""
    out: dict = {}
    for key, v in op.items():
        if key in ("op", *vocab.KINDS) or v is None:
            continue
        ours = vocab.canonical(kind, key)
        if ours is None:
            allowed = ", ".join(list(vocab.ATTRS[kind]) + list(vocab.ALIASES[kind]))
            raise AgentError("invalid_input", f"set: {key!r} is not a settable {kind} attribute",
                             f"{kind} attributes: {allowed} (`chatlmp edits`)")
        if ours in out:
            raise AgentError("invalid_input", f"set: {ours!r} is given twice (as {ours} and as its PyPSA name)")
        out[ours] = v
    if not out:
        raise AgentError("invalid_input", f"set: give at least one {kind} attribute",
                         f"{kind} attributes: {', '.join(vocab.ATTRS[kind])}")
    return out


def _x_pu(n, comp: str, name: str) -> float:
    df = n.c[comp].static
    base = base_mva(n)
    if comp == "Line":
        return float(df.at[name, "x"]) / (float(n.buses.at[df.at[name, "bus0"], "v_nom"]) ** 2 / base)
    return float(df.at[name, "x"]) / (float(df.at[name, "s_nom"]) / base)


def _set(n, op: dict, base, undo: list) -> Change:
    kind = _element_kind(op, "set")
    attrs = _set_attrs(op, kind)
    comp, name = refs.resolve(n, kind, op[kind])
    typed = {}
    for a, v in attrs.items():
        t = vocab.ATTRS[kind][a][1]
        if t is bool:
            if not isinstance(v, (bool, int)) and str(v).lower() not in ("true", "false", "1", "0"):
                raise AgentError("invalid_input", f"set: {a} must be true or false, not {v!r}")
            typed[a] = v if isinstance(v, bool) else str(v).lower() in ("true", "1")
        elif t is str:
            typed[a] = str(v)
        elif t is int:
            try:
                typed[a] = int(v)
            except (TypeError, ValueError):
                raise AgentError("invalid_input", f"set: {a} must be an integer, not {v!r}") from None
        else:
            typed[a] = _num({"op": "set", a: v}, a)
    state = {a: v for a, v in typed.items() if vocab.ATTRS[kind][a][2] in ("state", "both")}
    net = {a: v for a, v in typed.items() if vocab.ATTRS[kind][a][2] != "state"}
    lab = refs.label(n, comp, name)
    if net:
        {"bus": _set_bus, "branch": _set_branch, "gen": _set_gen, "load": _set_load}[kind](n, comp, name, net, base,
                                                                                         undo)
    if any(a in IMPEDANCE_ATTRS for a in net):
        ck = "impedance"
    elif net and all(a in RATING_ATTRS for a in net):
        ck = "rating"
    elif net and all(a in COST_ATTRS for a in net):
        ck = "cost"
    else:
        ck = "attribute" if net else "state"
    return Change(op, f"Set {lab}: " + ", ".join(_show(kind, a, v) for a, v in typed.items()), undo,
                  state={kind: {name: state}} if state else {}, kind=ck)


_UNITS = {"pmax": "MW", "pmin": "MW", "p": "MW", "pd": "MW", "qd": "MVAr", "qmax": "MVAr", "qmin": "MVAr",
          "rate": "MVA", "rate_b": "MVA", "rate_c": "MVA", "cost": "$/MWh", "kv": "kV", "v": "pu", "r": "pu",
          "x": "pu", "b": "pu", "r_ohm": "Ω", "x_ohm": "Ω", "shift": "°", "vmin": "pu", "vmax": "pu"}


def _show(kind: str, a: str, v) -> str:
    if isinstance(v, bool):
        return f"{a} {'on' if v else 'off'}" if a == "on" else f"{a} {v}"
    if isinstance(v, float):
        return f"{a} {v:g}" + (f" {_UNITS[a]}" if a in _UNITS else "")
    return f"{a} {v}"


def _set_bus(n, comp, name, a: dict, base, undo) -> None:
    B = n.buses
    if "kv" in a and not a["kv"] > 0:
        raise AgentError("invalid_input", "set: kv must be > 0")
    vmin = a.get("vmin", float(B.at[name, "v_mag_pu_min"]))
    vmax = a.get("vmax", float(B.at[name, "v_mag_pu_max"]))
    if not vmin < vmax:
        raise AgentError("invalid_input", f"set: vmin ({vmin:g}) must be below vmax ({vmax:g})")
    cols = {vocab.ATTRS["bus"][k][0]: v for k, v in a.items()}
    if "kv" in a:  # a shunt keeps its MVAr at nominal voltage (siemens scale with 1/kV²); lines keep their ohms
        ratio = (float(B.at[name, "v_nom"]) / a["kv"]) ** 2
        S = n.shunt_impedances
        for s in S.index[S["bus"] == name]:
            _assign(n, "ShuntImpedance", s, {"g": float(S.at[s, "g"]) * ratio, "b": float(S.at[s, "b"]) * ratio}, undo)
    _assign(n, "Bus", name, cols, undo)


def _set_branch(n, comp, name, a: dict, base, undo) -> None:
    df = n.c[comp].static
    for k in ("rate", "rate_b", "rate_c"):
        if k in a and not a[k] >= 0:
            raise AgentError("invalid_input", f"set: {k} must be a finite MVA ≥ 0 (0 means unrated)")
    if ("tap" in a or "shift" in a) and comp != "Transformer":
        raise AgentError("invalid_input", f"set: branch {name} is a line; tap and shift belong to transformers",
                         "remove it and add_branch kind=transformer with the same terminals")
    if ("r_ohm" in a or "x_ohm" in a) and comp != "Line":
        raise AgentError("invalid_input", f"set: {name} is a transformer, whose impedance is per unit", "use r= and x=")
    if "tap" in a and a["tap"] < 0:
        raise AgentError("invalid_input", "set: tap must be ≥ 0 (0 means 1)")
    if "x_scale" in a:
        if not a["x_scale"] > 0:
            raise AgentError("invalid_input", "set: x_scale must be > 0")
        if "x" in a or "x_ohm" in a:
            raise AgentError("invalid_input", "set: give x, x_ohm or x_scale, not two of them")
    if sum(k in a for k in ("x", "x_ohm", "x_scale")) > 1:
        raise AgentError("invalid_input", "set: give one of x, x_ohm or x_scale")
    if "r" in a and "r_ohm" in a:
        raise AgentError("invalid_input", "set: give r or r_ohm, not both")
    pu = {k: a[k] for k in ("r", "x", "b") if k in a}
    if "x_scale" in a:
        pu["x"] = _case_x_pu(n, base, comp, name) * a["x_scale"]
    if abs(pu.get("x", a.get("x_ohm", 1.0))) < X_MIN:
        raise AgentError("invalid_input", "set: a branch reactance of 0 makes the DC model singular")
    # ratings first, so impedances given per unit are converted on the new base (as the builder does)
    undo.append(("put", comp, name, {c: df.at[name, c] for c in ("s_nom", "s_nom_extendable", "r", "x", "b", "g")}))
    if "rate" in a:
        set_branch_rating(n, comp, name, a["rate"])
    if pu:
        set_branch_impedance(n, comp, name, **pu)
    for k in ("r_ohm", "x_ohm"):
        if k in a:
            df.at[name, k[0]] = a[k]
    rest = {}
    for k in ("rate_b", "rate_c"):
        if k in a:
            rest[vocab.ATTRS["branch"][k][0]] = a[k]
    if "tap" in a:
        rest["tap_ratio"] = a["tap"] if a["tap"] > 0 else 1.0
        if "gs_tap_unset" in df.columns:
            rest["gs_tap_unset"] = a["tap"] == 0
    if "shift" in a:
        rest["phase_shift"] = a["shift"]
    if rest:
        _assign(n, comp, name, rest, undo)


def _case_x_pu(n, base, comp: str, name: str) -> float:
    """The branch's reactance in the case (`base`), per unit; a branch an edit added: its present one."""
    if base is not None and name in base.c[comp].static.index:
        return _x_pu(base, comp, name)
    return _x_pu(n, comp, name)


def _set_gen(n, comp, name, a: dict, base, undo) -> None:
    G = n.generators
    p_nom = float(G.at[name, "p_nom"])
    pmax_now = float(G.at[name, "p_max_pu"]) * p_nom
    pmin_now = float(G.at[name, "p_min_pu"]) * p_nom
    pmax, pmin = a.get("pmax", pmax_now), a.get("pmin", pmin_now)
    if pmin > pmax:
        raise AgentError("invalid_input", f"set: pmax ({pmax:g}) is below pmin ({pmin:g})",
                         f"set pmin too, e.g. pmin={min(pmin, pmax):g}")
    qmax = a.get("qmax", float(G.at[name, "gs_qmax"]) if "gs_qmax" in G.columns else math.inf)
    qmin = a.get("qmin", float(G.at[name, "gs_qmin"]) if "gs_qmin" in G.columns else -math.inf)
    if qmin > qmax:
        raise AgentError("invalid_input", f"set: qmin ({qmin:g}) is above qmax ({qmax:g})")
    cols: dict = {}
    if "pmax" in a or "pmin" in a:  # the builder's convention: p_nom = |Pmax| (|Pmin| when Pmax is 0), signed bounds
        nom = abs(pmax) if pmax != 0 else abs(pmin)
        cols.update(p_nom=nom, p_max_pu=pmax / nom if nom > 0 else 1.0, p_min_pu=pmin / nom if nom > 0 else 0.0)
    for k in ("qmax", "qmin", "cost", "c2", "c0", "fuel"):
        if k in a:
            cols[vocab.ATTRS["gen"][k][0]] = a[k]
    if any(k in a for k in ("cost", "c2", "c0")) and "gs_gencost" in G.columns and G.at[name, "gs_gencost"]:
        cols["gs_gencost"] = ""  # the unit is priced by its columns from now on, not the source's own curve
    if cols:
        _assign(n, "Generator", name, cols, undo)


def _set_load(n, comp, name, a: dict, base, undo) -> None:
    _assign(n, "Load", name, {vocab.ATTRS["load"][k][0]: v for k, v in a.items()}, undo)


def _constraint_limit(n, op: dict, base, undo: list) -> Change:
    mw = _num(op, "mw", required=True)
    if mw < 0:
        raise AgentError("invalid_input", "constraint_limit: mw must be ≥ 0")
    if op.get("interface") is None:
        if op.get("branch") is None:
            raise AgentError("invalid_input", "constraint_limit: give interface or branch")
        ch = _set(n, {"op": "set", "branch": op["branch"], "rate": mw}, base, undo)
        comp, name = refs.resolve(n, "branch", op["branch"])
        ch.op, ch.label = op, f"Limit {refs.label(n, comp, name)} → {mw:.0f} MW"
        return ch
    gs = n.meta.get("gs") or {}
    mon = (gs.get("meta") or {}).get("monitor")
    names = [i["name"] for i in mon["interfaces"]] if mon else []
    if op["interface"] not in names:
        raise AgentError("not_found", f"no interface {op['interface']!r} in this case's monitored set",
                         f"interfaces: {', '.join(names[:20]) or 'none'}")
    undo.append(("meta", n.meta))
    mon = {**mon, "interfaces": [{**i, "rating": mw} if i["name"] == op["interface"] else i for i in mon["interfaces"]]}
    n.meta = {**n.meta, "gs": {**gs, "meta": {**gs["meta"], "monitor": mon}}}  # shallow copies: the case's stays
    return Change(op, f"Limit {op['interface']} → {mw:.0f} MW", undo, kind="rating")


# ---- the edited case ----------------------------------------------------------------------------------------------
def edited_view(n, base_view):
    """The array view of `n`, an edited copy of the case's Network (`base_view.n`), with the case's row-indexed
    metadata in the view's rows: the one definition of an edited case, for the session and for pool workers."""
    from .view import View

    view = View(n)
    _realign_meta(view, base_view)
    return view


def row_lists(base_view) -> list[tuple[str, str]]:
    """(key, kind) of each row-indexed list in the case metadata that is not an element column (each branch's
    route, say): a list over the case's buses, branches or units, in the case's row order."""
    sizes = {"branch": base_view.case.nl, "bus": base_view.case.nb, "gen": base_view.case.ng}
    out = []
    for key, value in base_view.case.meta.items():
        if not isinstance(value, list) or key == "contingencies":
            continue
        kind = next((k for k in ("branch", "bus", "gen") if key.startswith(k + "_")), None)
        if kind is not None and len(value) == sizes[kind]:
            out.append((key, kind))
    return out


def _realign_meta(view, base_view) -> None:
    """Row-indexed lists in the case metadata (`row_lists`) are the case's rows: put them in the view's row order,
    matching elements by name (None for an element an edit added). Not by `gs_row`: on an upload of an edited export
    that has gaps (removed rows) and NaN (added elements), and is not the base view's position."""
    if base_view is None:
        return
    m = view.case.meta
    if view.case.nl == base_view.case.nl and np.array_equal(view.branch_names, base_view.branch_names) \
            and np.array_equal(view.bus_names, base_view.bus_names) \
            and np.array_equal(view.gen_names, base_view.gen_names):
        return  # the case's own elements in the case's order
    names = {"branch": "branch_names", "bus": "bus_names", "gen": "gen_names"}
    rows: dict = {}
    for key, kind in row_lists(base_view):
        if kind not in rows:
            at = {str(k): i for i, k in enumerate(getattr(base_view, names[kind]))}
            rows[kind] = [at.get(str(k), -1) for k in getattr(view, names[kind])]
        value = m.get(key)
        if isinstance(value, list) and len(value) == len(base_view.case.meta[key]):
            m[key] = [value[r] if r >= 0 else None for r in rows[kind]]


