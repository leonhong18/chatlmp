"""The session's edits as a list a person reads (docs/flexibility.md, "The edit list"): what each edit changed, on which
element, from what value to what, and how to run the same scenario from the CLI or over MCP.

`capture` runs around every applied op (`Session.apply`): it names the element the op acts on (`target`: its kind and
name) and reads the attributes the op sets before and after it, with the case's own value beside them (`values`:
attribute -> [before, after, case]). Values are in the project's units, read from the session's array view and
working state, the same numbers the UI shows: MVA, MW, MVAr, $/MWh, per unit on the system base, degrees.

`entry` turns an edit into the row the UI lists (its plain label: "Raymondville 345 – San Juan 345: rating 1,327 →
1,062 MVA (80%)"), `elements` reads every editable attribute of a few elements now and in the case (the inspectors'
editors), `patch` gives the network payload's columns an edit changed (so the UI's copy follows a derate without a
re-fetch). The CLI command and the MCP call that run the session's edits as one scenario are the agent layer's
(`chatlmp.agent.reproduce`), written in its own syntax.
"""
from __future__ import annotations

import math

import numpy as np

from .model.case import BR_B, BR_R, BR_X, PD, PG, PMAX, PMIN, RATE_A, RATE_B, RATE_C, SHIFT, TAP, VG

BRANCH_ATTRS = ("on", "rate", "rate_b", "rate_c", "r", "x", "b", "tap", "shift")
GEN_ATTRS = ("on", "p", "v", "pmax", "pmin", "cost")
LOAD_ATTRS = ("pd", "qd")
_BRANCH_COL = {"rate": RATE_A, "rate_b": RATE_B, "rate_c": RATE_C, "r": BR_R, "x": BR_X, "b": BR_B, "tap": TAP,
               "shift": SHIFT}
# the attribute an alias or a derived input sets (`x_scale` and `x_ohm` set x, `r_ohm` sets r)
_SETS = {"x_scale": "x", "x_ohm": "x", "r_ohm": "r"}
# how a plain label names an attribute, its unit and whether it reads as a share of the case's value
_WORDS = {"rate": ("rating", "MVA"), "rate_b": ("rating B", "MVA"), "rate_c": ("rating C", "MVA"), "r": ("r", "pu"),
          "x": ("x", "pu"), "b": ("b", "pu"), "tap": ("tap", ""), "shift": ("phase shift", "°"),
          "p": ("dispatch", "MW"), "v": ("voltage setpoint", "pu"), "pmax": ("capacity", "MW"), "pmin": ("Pmin", "MW"),
          "cost": ("energy cost", "$/MWh"), "pd": ("load", "MW"), "qd": ("reactive load", "MVAr"),
          "factor": ("load factor", "")}
_SHARE = {"rate", "rate_b", "rate_c", "r", "x", "b", "pmax", "pd", "qd"}


# ---- what an op acts on --------------------------------------------------------------------------------------------
def target(s, op: dict) -> tuple[str, str] | None:
    """(kind, name) of the element `op` acts on in the session's network as it is now, or None (a group, a scenario
    knob, an element that does not exist yet)."""
    from .pypsa_model import refs

    kind = op.get("op")
    n = s.net
    if n is None:
        return None
    field = {"branch_status": "branch", "branch_rating": "branch", "branch_impedance": "branch", "gen_p": "gen",
             "gen_v": "gen", "gen_status": "gen"}.get(kind)
    if kind in ("set", "remove"):
        field = next((k for k in ("bus", "branch", "gen", "load") if op.get(k) is not None), None)
    elif kind == "constraint_limit" and op.get("branch") is not None:
        field = "branch"
    elif kind == "load_scale" and op.get("bus") is not None:
        name = refs.bus_by_number(n, int(op["bus"]))
        return None if name is None else ("bus", name)
    if field is None:
        return None
    try:
        return field, refs.resolve(n, field, op[field])[1]
    except Exception:  # the op itself reports a reference that does not resolve
        return None


def attrs(op: dict) -> list[str]:
    """The attributes `op` sets, by the project's names (`chatlmp edits`)."""
    from .pypsa_model import vocab

    kind = op.get("op")
    if kind == "branch_status" or kind == "gen_status":
        return ["on"]
    if kind == "branch_rating":
        return [{"a": "rate", "b": "rate_b", "c": "rate_c"}.get(str(op.get("which", "a")).lower(), "rate")]
    if kind == "constraint_limit":
        return ["rate"] if op.get("branch") is not None else []
    if kind == "branch_impedance":
        return list(dict.fromkeys(_SETS.get(k, k) for k in ("r", "x", "b", "x_scale") if op.get(k) is not None))
    if kind == "gen_p":
        return ["p"]
    if kind == "gen_v":
        return ["v"]
    if kind == "load_scale":
        return ["factor", "pd"] if op.get("bus") is not None else []
    if kind == "set":
        el = next((k for k in vocab.KINDS if op.get(k) is not None), None)
        if el is None:
            return []
        out = []
        for k in op:
            if k in ("op", *vocab.KINDS):
                continue
            a = vocab.canonical(el, k)
            if a is not None:
                out.append(_SETS.get(a, a))
        return list(dict.fromkeys(out))
    return []


# ---- reading values ---------------------------------------------------------------------------------------------
def _rows(view, kind: str) -> dict:
    cache = view.__dict__.setdefault("_edit_list_rows", {})
    if kind not in cache:
        names = {"branch": view.branch_names, "gen": view.gen_names, "bus": view.bus_names}[kind]
        cache[kind] = {str(x): i for i, x in enumerate(names)}
    return cache[kind]


def _f(x) -> float | None:
    x = float(x)
    return x if math.isfinite(x) else None


def _cost(net, name: str, g: int, gencost) -> float | None:
    """A unit's energy cost in $/MWh: the linear term of its cost curve under the session's cost model."""
    row = None if gencost is None else np.asarray(gencost[g], float)
    if row is not None and int(row[0]) == 2:
        n = int(row[3])
        return _f(row[4 + n - 2]) if n >= 2 else 0.0
    if row is not None and int(row[0]) == 1 and int(row[3]) >= 2:  # piecewise linear: the first segment's slope
        x0, y0, x1, y1 = row[4], row[5], row[6], row[7]
        return _f((y1 - y0) / (x1 - x0)) if x1 != x0 else None
    G = net.generators
    return _f(G.at[name, "marginal_cost"]) if name in G.index else None


def read(s, kind: str, name: str, want, base: bool = False) -> dict:
    """The attributes `want` of one element, now (`base=False`, the session's network and operating point) or in the
    case (`base=True`, the case's own network and its starting point); an element the case lacks reads as {}."""
    view = s.base_view if base else s.view
    net = s.base_net if base else s.net
    st = s.initial if base else s.state
    if view is None:
        return {}
    out: dict = {}
    if kind == "branch":
        k = _rows(view, "branch").get(name)
        if k is None:
            return {}
        br = view.case.branch
        for a in want:
            if a == "on":
                out[a] = bool(st.branch_on[k]) if k < len(st.branch_on) else None
            elif a in _BRANCH_COL:
                v = _f(br[k, _BRANCH_COL[a]])
                out[a] = (v or 1.0) if a == "tap" else v
    elif kind == "gen":
        g = _rows(view, "gen").get(name)
        if g is None:
            return {}
        gen = view.case.gen
        for a in want:
            if a == "on":
                out[a] = bool(st.gen_on[g])
            elif a == "p":
                out[a] = _f(st.pg[g]) if not base else _f(gen[g, PG])
            elif a == "v":
                out[a] = _f(st.vg[g]) if not base else _f(gen[g, VG])
            elif a == "pmax":
                out[a] = _f(st.pmax[g]) if not base else _f(gen[g, PMAX])
            elif a == "pmin":
                out[a] = _f(gen[g, PMIN])
            elif a == "cost":
                gencost = s.gencost() if not base else view.case.meta.get("cost_models", {}).get(st.cost_model)
                out[a] = _cost(net, name, g, gencost if gencost is not None else view.case.gencost)
    elif kind == "load":
        Ld = net.loads
        if name not in Ld.index:
            return {}
        for a in want:
            if a in ("pd", "qd"):
                out[a] = _f(Ld.at[name, "p_set" if a == "pd" else "q_set"])
    elif kind == "bus":
        b = _rows(view, "bus").get(name)
        if b is None:
            return {}
        for a in want:
            if a == "pd":
                out[a] = _f(s._pd_for(st)[b]) if not base else _f(view.case.bus[b, PD])
            elif a == "factor":
                out[a] = float(st.bus_scale.get(str(b), 1.0))
    return out


def capture(s, op: dict):
    """Before an op: its target, the attributes it sets and their values now and in the case. `finish` completes it."""
    t = target(s, op)
    if t is None:
        return None
    want = attrs(op)
    return t, _name(s, *t), want, read(s, *t, want) if want else {}, read(s, *t, want, base=True) if want else {}


def finish(s, e, pre) -> None:
    """After an op: put its target and values on the edit (`Edit.target`, `Edit.values`)."""
    if pre is None:
        if e.op.get("op", "").startswith("add_"):  # what an add made
            kind = {"add_bus": "bus", "add_branch": "branch", "add_gen": "gen", "add_load": "load"}[e.op["op"]]
            names = (e.structure()["added"] or {}).get(kind) or []
            if names:
                e.target = {"kind": kind, "key": str(names[0]), "name": _name(s, kind, str(names[0])) or str(names[0])}
        return
    (kind, name), label, want, before, base = pre
    # the name as it read when the op applied: the list keeps it should a later edit remove the element
    e.target = {"kind": kind, "key": str(name), "name": label or str(name)}
    if e.op.get("op") == "remove":
        return
    after = read(s, kind, name, want)
    e.values = {a: [before.get(a), after.get(a), base.get(a)] for a in want if a in before or a in after}


# ---- the list ---------------------------------------------------------------------------------------------------
def _name(s, kind: str, key: str) -> str | None:
    """A person's name for an element in the session's network now; None when it is not there."""
    from .pypsa_model import refs

    n = s.net
    comp = {"bus": "Bus", "gen": "Generator", "load": "Load"}.get(kind)
    try:
        if kind == "branch":
            comp = "Line" if key in n.lines.index else "Transformer" if key in n.transformers.index else None
            if comp is None:
                return None
            text = refs.label(n, comp, key)
            return text[:-3] if text.endswith(" #1") else text
        if comp == "Bus":
            return refs.bus_label(n, key) if key in n.buses.index else None
        if comp == "Generator" and key in n.generators.index:
            return f"Unit {refs.label(n, comp, key)} ({n.generators.at[key, 'carrier']})"
        if comp == "Load" and key in n.loads.index:
            return f"Load {refs.label(n, comp, key)}"
    except Exception:
        pass
    return None


def _num(a: str, v) -> str:
    if v is None:
        return "—"
    if isinstance(v, bool):
        return "on" if v else "off"
    if a == "cost":
        return f"${v:,.2f}"
    if a in ("r", "x", "b"):
        return f"{v:.5f}"
    if a in ("v", "tap"):
        return f"{v:.4f}"
    if a == "factor":
        return f"×{v:.2f}"
    if a == "shift":
        return f"{v:g}"
    if abs(v) >= 100 or v == round(v):
        return f"{v:,.0f}"
    return f"{v:,.1f}"


def _share(after, base) -> str:
    """The value as a share of the case's: a whole percent when it is that share at the precision the UI sends a pick
    or a typed percent with (two decimals: 80% of a 6.27 MVA rating is sent as 5.02, and reads 80%, not 80.1%)."""
    if after is None or base in (None, 0):
        return ""
    p = 100.0 * after / base
    q = round(p)
    if abs(p - q) < 0.05 or abs(after - round(base * q / 100, 2)) < 1e-9:
        return f" ({q:.0f}%)"
    return f" ({p:.1f}%)"


def plain(s, e) -> str:
    """A person's label for one edit: the element, then each attribute it set from its value before to after it."""
    t = getattr(e, "target", None)
    vals = getattr(e, "values", None)
    if not t or not vals:
        return e.label
    who = _name(s, t["kind"], t["key"]) or t.get("name") or t["key"]
    parts = []
    for a, (before, after, base) in vals.items():
        if a == "on":
            parts.append(("back in service" if t["kind"] == "branch" else "on") if after else
                         ("out of service" if t["kind"] == "branch" else "off"))
            continue
        word, unit = _WORDS.get(a, (a, ""))
        unit = "" if a == "cost" else f" {unit}" if unit and unit != "°" else unit
        text = f"{word} {_num(a, before)} → {_num(a, after)}{unit}"
        if a == "cost":
            text += "/MWh"
        if a in _SHARE:
            text += _share(after, base)
        parts.append(text)
    return f"{who}: {', '.join(parts)}"


def entry(s, e) -> dict:
    """One edit as the history lists it: its label, op, target (with its position in the network payload now, -1
    once it is gone) and values."""
    out = {"label": e.label, "op": e.op}
    t = getattr(e, "target", None)
    if t is not None and s.view is not None:
        row = -1
        if t["kind"] in ("branch", "gen", "bus"):
            row = _rows(s.view, t["kind"]).get(t["key"], -1)
        elif t["kind"] == "load":
            idx = s.net.loads.index
            row = int(idx.get_loc(t["key"])) if t["key"] in idx else -1
        out["target"] = {**t, "row": row}
        out["plain"] = plain(s, e)
    if getattr(e, "values", None):
        out["values"] = e.values
    return out


# ---- the inspectors' editors ------------------------------------------------------------------------------------
def _pair(now: dict, base: dict) -> dict:
    return {a: {"now": now.get(a), "base": base.get(a)} for a in now}


def elements(s, branch=(), gen=(), bus=()) -> dict:
    """Every editable attribute of the branches, units and buses (with their loads) at these positions in the network
    payload, now and in the case (`base`: None for an element an edit added)."""
    view, net = s.view, s.net
    out: dict = {"network_version": s.net_version, "branch": [], "gen": [], "bus": []}
    for k in branch:
        name = str(view.branch_names[int(k)])
        comp = view.branch_comp[int(k)]
        out["branch"].append({"row": int(k), "key": name, "label": _name(s, "branch", name) or name,
                              "transformer": comp == "Transformer",
                              "values": _pair(read(s, "branch", name, BRANCH_ATTRS),
                                              read(s, "branch", name, BRANCH_ATTRS, base=True))})
    models = s.case.meta.get("cost_models") or {}
    gs = (net.meta.get("gs") or {}).get("cost_models") or {}
    # a cost edit sets the network's own cost columns: the cost model reads them unless it keeps a table of its own
    # (the case's, or one the session loaded)
    live = s.state.cost_model not in s.state.cost_tables and (s.state.cost_model not in models
                                                              or gs.get(s.state.cost_model) == "")
    for g in gen:
        name = str(view.gen_names[int(g)])
        out["gen"].append({"row": int(g), "key": name, "label": _name(s, "gen", name) or name,
                           "fuel": str(net.generators.at[name, "carrier"]), "cost_editable": bool(live),
                           "cost_model": s.state.cost_model,
                           "values": _pair(read(s, "gen", name, GEN_ATTRS), read(s, "gen", name, GEN_ATTRS, base=True))})
    Ld = net.loads
    for b in bus:
        name = str(view.bus_names[int(b)])
        loads = []
        for ld in Ld.index[Ld["bus"] == name]:
            loads.append({"key": str(ld), "on": bool(Ld.at[ld, "active"]),
                          "values": _pair(read(s, "load", ld, LOAD_ATTRS), read(s, "load", ld, LOAD_ATTRS, base=True))})
        out["bus"].append({"row": int(b), "key": name, "label": _name(s, "bus", name) or name,
                           "number": int(view.case.bus_ids[int(b)]), "loads": loads,
                           "values": _pair(read(s, "bus", name, ("pd", "factor")),
                                           read(s, "bus", name, ("pd", "factor"), base=True))})
    return out


# ---- the network payload's columns an edit changed -----------------------------------------------------------------
def arr(x, nd: int) -> list:
    """Rounded as the network payload rounds (`api/serialize.arr`): NaN and infinity are None."""
    a = np.asarray(x, dtype=float)
    return [v if math.isfinite(v) else None for v in np.round(a, nd).tolist()]


def patch(s, edits, from_version: int) -> dict | None:
    """The network payload's columns (`api/serialize.py`, at its rounding) that `edits` (the steps one response
    reports: an edit, an undo, a redo, a rewrite's edits off and on) changed, for the elements they act on, as of the
    network now: `{"from": the network version before the step, "to": now, "branch": {"rows", "rate", "r", "x", "b",
    "tap"}, "gen": {"rows", "pmax", "pmin"}, "load": {"rows", "p", "q"}, "bus": {"rows", "pd"}}`. None when a step
    reset the network: the client re-fetches it instead."""
    view, net = s.view, s.net
    if view is None or any(e.op.get("op") == "reset" for e in edits):
        return None
    rows: dict[str, set] = {"branch": set(), "gen": set(), "load": set(), "bus": set()}
    Ld = net.loads
    for e in edits:
        t = getattr(e, "target", None)
        if not t:
            continue
        if t["kind"] in ("branch", "gen", "bus"):
            r = _rows(view, t["kind"]).get(t["key"])
            if r is not None:
                rows[t["kind"]].add(r)
        elif t["kind"] == "load" and t["key"] in Ld.index:
            rows["load"].add(int(Ld.index.get_loc(t["key"])))
            b = _rows(view, "bus").get(str(Ld.at[t["key"], "bus"]))
            if b is not None:
                rows["bus"].add(b)
    c, st = view.case, s.state
    out: dict = {"from": from_version, "to": s.net_version}
    k = sorted(rows["branch"])
    if k:
        br = c.branch[k]
        out["branch"] = {"rows": k, "rate": arr(br[:, RATE_A], 1), "r": arr(br[:, BR_R], 6), "x": arr(br[:, BR_X], 6),
                         "b": arr(br[:, BR_B], 5), "tap": arr(br[:, TAP], 4)}
    g = sorted(rows["gen"])
    if g:
        out["gen"] = {"rows": g, "pmax": arr(st.pmax[g], 1), "pmin": arr(c.gen[g, PMIN], 1)}
    ld = sorted(rows["load"])
    if ld:
        out["load"] = {"rows": ld, "p": arr(Ld["p_set"].to_numpy(float)[ld], 1), "q": arr(Ld["q_set"].to_numpy(float)[ld], 1)}
    b = sorted(rows["bus"])
    if b:
        out["bus"] = {"rows": b, "pd": arr(c.bus[b, PD], 1)}
    return out
