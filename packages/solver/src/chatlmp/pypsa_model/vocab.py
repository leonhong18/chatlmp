"""The settable attributes of `set` and the PyPSA attribute each one maps to (docs/flexibility.md, "The ops": the
`set` attributes table).

Plain data with no imports, so validating an op or listing the vocabulary (`chatlmp edits`) never loads PyPSA.
Each attribute has the project's name (the agent grammar's) and may be given by its PyPSA name instead (`p_nom` for
`pmax`, `s_nom` for `rate`, `marginal_cost` for `cost`, `active` for `on`, ...). Units are the project's: MW, MVA,
kV, per unit on the system base for branch impedances (`r_ohm` and `x_ohm` give a line's in ohm), degrees.

`where` says what an attribute changes:
- `network`: the element in the session's Network (a frame assignment, undone by assigning the old value back);
- `state`: the operating point the solves read (status, dispatch, setpoint), as `branch_status`, `gen_status`,
  `gen_p` and `gen_v` always have; a Network exported from the session carries it (`Session.export_network`);
- `both`: a unit's Pmax is a network attribute (`p_nom`) and part of the operating point (renewable availability).
"""
from __future__ import annotations

# kind -> attribute -> (PyPSA attribute, type, where, description)
ATTRS: dict[str, dict[str, tuple[str, type, str, str]]] = {
    "bus": {
        "kv": ("v_nom", float, "network", "nominal kV (a line's ohms stay, so its per-unit impedance follows)"),
        "lon": ("x", float, "network", "longitude"),
        "lat": ("y", float, "network", "latitude"),
        "area": ("gs_area", int, "network", "area number"),
        "zone": ("gs_zone", int, "network", "zone number"),
        "vmin": ("v_mag_pu_min", float, "network", "lower voltage limit, pu"),
        "vmax": ("v_mag_pu_max", float, "network", "upper voltage limit, pu"),
        "label": ("gs_name", str, "network", "display name"),
    },
    "branch": {
        "on": ("active", bool, "state", "in service"),
        "rate": ("s_nom", float, "network", "rate A in MVA, the limit every tool enforces (0 = unrated)"),
        "rate_b": ("gs_rate_b", float, "network", "rate B, MVA"),
        "rate_c": ("gs_rate_c", float, "network", "rate C, MVA"),
        "r": ("r", float, "network", "series resistance, pu on the system base"),
        "x": ("x", float, "network", "series reactance, pu on the system base (not 0)"),
        "b": ("b", float, "network", "total charging susceptance, pu on the system base"),
        "r_ohm": ("r", float, "network", "a line's series resistance in ohm"),
        "x_ohm": ("x", float, "network", "a line's series reactance in ohm (not 0)"),
        "x_scale": ("x", float, "network", "the case's reactance times this factor (> 0)"),
        "tap": ("tap_ratio", float, "network", "a transformer's off-nominal ratio on the from side (0 means 1)"),
        "shift": ("phase_shift", float, "network", "a transformer's phase shift, degrees"),
    },
    "gen": {
        "on": ("active", bool, "state", "in service"),
        "p": ("p_set", float, "state", "dispatch, MW (clipped to the unit's limits)"),
        "v": ("gs_vset", float, "state", "voltage setpoint, pu"),
        "pmax": ("p_nom", float, "both", "maximum output, MW"),
        "pmin": ("p_min_pu", float, "network", "minimum output, MW (negative for storage)"),
        "qmax": ("gs_qmax", float, "network", "reactive limit, MVAr"),
        "qmin": ("gs_qmin", float, "network", "reactive limit, MVAr"),
        "cost": ("marginal_cost", float, "network", "marginal cost, $/MWh (the network's own cost columns)"),
        "c2": ("gs_c2", float, "network", "quadratic cost coefficient, $/MW²h"),
        "c0": ("gs_c0", float, "network", "no-load cost, $/h"),
        "fuel": ("carrier", str, "network", "fuel (gas, coal, nuclear, wind, solar, hydro, oil, biomass, storage, ...)"),
    },
    "load": {
        "pd": ("p_set", float, "network", "active load, MW (area, zone and bus scaling apply on top)"),
        "qd": ("q_set", float, "network", "reactive load, MVAr"),
    },
}

# PyPSA names accepted in place of ours (kind -> PyPSA name -> ours)
ALIASES: dict[str, dict[str, str]] = {
    "bus": {"v_nom": "kv", "x": "lon", "y": "lat", "v_mag_pu_min": "vmin", "v_mag_pu_max": "vmax"},
    "branch": {"s_nom": "rate", "active": "on", "tap_ratio": "tap", "phase_shift": "shift"},
    "gen": {"p_nom": "pmax", "p_set": "p", "marginal_cost": "cost", "active": "on", "carrier": "fuel"},
    "load": {"p_set": "pd", "q_set": "qd"},
}

KINDS = ("bus", "branch", "gen", "load")


def canonical(kind: str, attr: str) -> str | None:
    """Our name for `attr` on `kind` (itself, or the one a PyPSA name stands for); None when it is not settable."""
    if attr in ATTRS[kind]:
        return attr
    return ALIASES[kind].get(attr)


def where(kind: str, attr: str) -> str:
    return ATTRS[kind][canonical(kind, attr)][2]


def table() -> dict:
    """The vocabulary as JSON: per kind, each attribute with its PyPSA name, type, what it changes and its meaning."""
    return {kind: [{"attr": a, "pypsa": p, "type": t.__name__, "changes": w, "description": d,
                    "aliases": sorted(k for k, v in ALIASES[kind].items() if v == a)}
                   for a, (p, t, w, d) in attrs.items()] for kind, attrs in ATTRS.items()}
