"""Synthetic published prices in the component schema of every market this package models (ERCOT, PJM, MISO, SPP, NYISO,
CAISO, IESO), built from a known network at the point: shift factors, loss sensitivities, energy prices per area and
shadow prices. Each market's file is rendered with its own column names, signs and rounding; no market's real data.

`case(name)` returns a `Case` that passes E0 and E1; `BROKEN` lists deliberately broken variants, each with the rung
it must fail and the words its reason must contain.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field, replace
from typing import Any, Callable

import numpy as np
import pandas as pd

from chatlmp_markets.backcast import Aggregate, ieso_clip_resplit
from chatlmp_markets.model import Area, Component, Location, Market, Reference, Rung

UTC = dt.timezone.utc
START = dt.datetime(2026, 1, 5, 6, tzinfo=UTC)  # 00:00 CST on Monday 2026-01-05


@dataclass
class World:
    intervals: list
    locations: list[str]
    area: dict[str, str]
    keys: list[str]
    sf: np.ndarray       # N × K
    ell: np.ndarray      # N
    lam: dict[str, np.ndarray]  # area -> (T,)
    mu: np.ndarray       # T × K

    def energy(self) -> np.ndarray:  # T × N
        return np.stack([self.lam[self.area[loc]] for loc in self.locations], axis=1)

    def congestion(self) -> np.ndarray:
        return -self.mu @ self.sf.T

    def loss(self) -> np.ndarray:
        return -self.energy() * self.ell[None, :]


def world(seed: int = 1, n: int = 10, k: int = 3, T: int = 48, areas=("A",), loss: bool = True,
          hourly: bool = True) -> World:
    rng = np.random.default_rng(seed)
    locs = [f"N{i:02d}" for i in range(n)]
    area = {loc: areas[i % len(areas)] for i, loc in enumerate(locs)}
    sf = np.round(rng.uniform(-0.5, 0.5, (n, k)), 4)
    sf[0] = 0.0  # the reference location
    ell = np.round(rng.uniform(-0.03, 0.05, n), 4) if loss else np.zeros(n)
    ell[0] = 0.0
    step = dt.timedelta(hours=1) if hourly else dt.timedelta(minutes=5)
    ivs = [START + step * (t + 1) for t in range(T)]
    lam = {a: np.round(rng.uniform(18, 60, T), 2) for a in areas}
    mu = np.zeros((T, k))
    for t in range(T):
        kind = t % 4
        if kind == 0:
            continue                                  # nothing binds
        if kind == 1:
            mu[t, (t // 4) % k] = rng.uniform(5, 150)  # one constraint binds alone
        else:
            on = rng.random(k) < 0.7
            on[rng.integers(k)] = True
            mu[t, on] = rng.uniform(5, 150, on.sum())
    mu = np.round(mu, 2)
    return World(ivs, locs, area, [f"C{j}" for j in range(k)], sf, ell, lam, mu)


@dataclass
class Case:
    name: str
    market: Market
    source: str
    frame: pd.DataFrame
    constraints: pd.DataFrame
    world: World
    aggregates: tuple = ()
    unconstrained: tuple | None = None
    e1: dict = field(default_factory=dict)  # extra check_e1 arguments
    expect: str = ""                         # broken cases: words the reason must contain
    rung: str = ""                           # broken cases: the rung that must fail


def _c(cid: str, source: str, col: str, sign: int = 1) -> Component:
    return Component(cid, {source: col}, {source: sign})


def _market(mid: str, tz: str, areas, components, e0: dict, e1: dict, locations=(), ref="N00") -> Market:
    r = Reference("bus", bus=ref)
    ic = {"America/Chicago": "ercot" if mid == "ercot" else "east", "America/Los_Angeles": "west"}.get(tz, "east")
    return Market(id=mid, title=f"{mid} schema (synthetic)", display_tz=tz,
                  areas=tuple(Area(a, ic, r, r, "energy") for a in areas), components=tuple(components),
                  locations=tuple(locations),
                  ladder=(Rung("E0", "decomposition residual", "within rounding", config=e0),
                          Rung("E1", "held-out congestion and loss residual", "median $0.01, p99 $0.05",
                               config=e1)))


def _frame(w: World, cols: dict[str, np.ndarray], interval="interval_end", location="location") -> pd.DataFrame:
    T, N = len(w.intervals), len(w.locations)
    df = pd.DataFrame({interval: np.repeat(np.array(w.intervals, dtype=object), N),
                       location: np.tile(np.array(w.locations, dtype=object), T)})
    for c, v in cols.items():
        df[c] = np.round(np.asarray(v, dtype=float).reshape(-1), 2)
    return df


def _constraints(w: World, key="constraint", shadow="shadow_price", sign: int = 1, drop=()) -> pd.DataFrame:
    rows = [{"interval_end": w.intervals[t], key: w.keys[j], shadow: sign * float(w.mu[t, j]), "limit": 100.0 + j}
            for t in range(len(w.intervals)) for j in range(len(w.keys)) if w.mu[t, j] > 0 and w.keys[j] not in drop]
    return pd.DataFrame(rows, columns=["interval_end", key, shadow, "limit"])


def _unconstrained(w: World) -> tuple:
    return tuple(w.intervals[t] for t in range(len(w.intervals)) if not w.mu[t].any())


def _add_aggregate(df: pd.DataFrame, w: World, agg: Aggregate, comps: dict[str, np.ndarray],
                   location="location") -> pd.DataFrame:
    """Publish an aggregate's rows: the weighted mean of its members' exact values, each column rounded."""
    idx = [w.locations.index(m) for m in agg.members]
    wts = np.array([agg.members[m] for m in agg.members], dtype=float)
    wts = wts / wts.sum()
    rows = pd.DataFrame({"interval_end": np.array(w.intervals, dtype=object), location: agg.id})
    for c, v in comps.items():
        rows[c] = np.round(np.asarray(v)[:, idx] @ wts, 2)
    return pd.concat([df, rows], ignore_index=True)


# ---- the markets ----------------------------------------------------------------------------------------------------
def miso() -> Case:
    w = world(seed=11)
    s = "da_exante_lmp"
    m = _market("miso", "America/Chicago", ("MISO",),
                [_c("energy", s, "MEC"), _c("loss", s, "MLC"), _c("congestion", s, "MCC")],
                {"source": s, "price": "LMP"}, {})
    E, L, C = w.energy(), w.loss(), w.congestion()
    df = _frame(w, {"MEC": E, "MLC": L, "MCC": C, "LMP": E + L + C})
    return Case("miso", m, s, df, _constraints(w), w, unconstrained=_unconstrained(w))


def pjm() -> Case:
    w = world(seed=12)
    s = "da_hrl_lmps"
    m = _market("pjm", "America/New_York", ("PJM",),
                [_c("energy", s, "system_energy_price_da"), _c("loss", s, "marginal_loss_price_da"),
                 _c("congestion", s, "congestion_price_da")], {"source": s, "price": "total_lmp_da"}, {})
    E, L, C = w.energy(), w.loss(), w.congestion()
    cols = {"system_energy_price_da": E, "marginal_loss_price_da": L, "congestion_price_da": C, "total_lmp_da": E + L + C}
    df = _frame(w, cols)
    hub = Aggregate("WESTERN HUB", {"N02": 0.4, "N03": 0.3, "N04": 0.2, "N05": 0.1})
    df = _add_aggregate(df, w, hub, cols)
    return Case("pjm", m, s, df, _constraints(w), w, aggregates=(hub,))


def spp() -> Case:
    w = world(seed=13, areas=("SWPP", "SWPW"))
    s = "da_lmp_by_location"
    locs = [Location(loc, "node", w.area[loc]) for loc in w.locations]
    m = _market("spp", "America/Chicago", ("SWPP", "SWPW"),
                [_c("energy", s, "MEC"), _c("loss", s, "MLC"), _c("congestion", s, "MCC")],
                {"source": s, "price": "LMP"}, {}, locations=locs)
    E, L, C = w.energy(), w.loss(), w.congestion()
    df = _frame(w, {"MEC": E, "MLC": L, "MCC": C, "LMP": E + L + C})
    return Case("spp", m, s, df, _constraints(w), w)


NY_LBMP, NY_LOSS, NY_CONG = "LBMP ($/MWHr)", "Marginal Cost Losses ($/MWHr)", "Marginal Cost Congestion ($/MWHr)"


def nyiso(cong_sign: int = -1) -> Case:
    w = world(seed=14)
    s = "damlbmp_gen"
    m = _market("nyiso", "America/New_York", ("NYCA",),
                [_c("loss", s, NY_LOSS), _c("congestion", s, NY_CONG, cong_sign)],
                {"source": s, "price": NY_LBMP, "implied": "energy"},
                {"shadow_sign": -1}, ref="N00")
    E, L, C = w.energy(), w.loss(), w.congestion()
    # posted congestion = −γC; the LBMP is λ_R + loss + γC; the reference bus has zero loss and congestion
    df = _frame(w, {NY_LBMP: E + L + C, NY_LOSS: L, NY_CONG: -C}, location="PTID Name")
    zone = Aggregate("ZONE_J", {"N06": 3.0, "N07": 1.0, "N08": 1.0})  # load weights (fitted in practice)
    df = _add_aggregate(df, w, zone, {NY_LBMP: E + L + C, NY_LOSS: L, NY_CONG: -C}, location="PTID Name")
    cons = _constraints(w, key="Limiting Facility", shadow="Constraint Cost($)", sign=-1)  # posted −μ
    return Case("nyiso", m, s, df, cons, w, aggregates=(zone,),
                e1={"key": "Limiting Facility", "shadow": "Constraint Cost($)"})


def caiso(ghg: bool = True) -> Case:
    w = world(seed=15, areas=("CISO", "PACW"))
    s = "prc_lmp"
    locs = [Location(loc, "node", w.area[loc]) for loc in w.locations]
    comps = [_c("energy", s, "MCE"), _c("loss", s, "MCL"), _c("congestion", s, "MCC")]
    if ghg:
        comps.append(_c("ghg", s, "MGHG"))
    m = _market("caiso", "America/Los_Angeles", ("CISO", "PACW"), comps, {"source": s, "price": "LMP"}, {},
                locations=locs)
    E, L, C = w.energy(), w.loss(), w.congestion()
    rng = np.random.default_rng(5)
    g = np.round(rng.uniform(0, 14, len(w.intervals)), 2)[:, None] * np.array(
        [1.0 if w.area[loc] == "PACW" else 0.0 for loc in w.locations])[None, :]
    df = _frame(w, {"MCE": E, "MCL": L, "MCC": C, "MGHG": g, "LMP": E + L + C + g})
    dlap = Aggregate("DLAP_PGAE-APND", {"N00": 2.0, "N02": 1.0, "N04": 1.0})  # CISO members
    df = _add_aggregate(df, w, dlap, {"MCE": E, "MCL": L, "MCC": C, "MGHG": g, "LMP": E + L + C + g})
    m = replace(m, locations=m.locations + (Location("DLAP_PGAE-APND", "lap", "CISO"),))
    return Case("caiso", m, s, df, _constraints(w), w, aggregates=(dlap,))


IESO_FLOOR, IESO_CAP = -100.0, 2000.0


def ieso(clip: bool = True) -> Case:
    w = world(seed=16)
    w.lam["ON"] = w.lam.pop("A")
    w.area = {loc: "ON" for loc in w.locations}
    w.lam["ON"][[9, 21]] = [1995.0, 2050.0]   # one hour near the cap, one above it
    w.mu[9] = [0.0, 80.0, 0.0]
    w.mu[21] = [60.0, 0.0, 40.0]
    s = "da_hourly_energy_lmp"
    m = _market("ieso", "America/Toronto", ("ON",),
                [_c("loss", s, "Energy Loss Price"), _c("congestion", s, "Energy Congestion Price")],
                {"source": s, "price": "LMP", "implied": "energy", "bounds": [IESO_FLOOR, IESO_CAP]}, {})
    E, L, C = w.energy(), w.loss(), w.congestion()
    if clip:
        lmp, _, L, C = ieso_clip_resplit(E, L, C, IESO_FLOOR, IESO_CAP)
    else:
        lmp = E + L + C
    df = _frame(w, {"LMP": lmp, "Energy Loss Price": L, "Energy Congestion Price": C})
    return Case("ieso", m, s, df, _constraints(w), w)


ERCOT_DEAD = ("N08", "N09")  # de-energized buses: priced at λ exactly (the NP 6.6.1 fallback)


def ercot() -> Case:
    w = world(seed=17, loss=False)
    w.lam["ERCOT"] = w.lam.pop("A")
    w.area = {loc: "ERCOT" for loc in w.locations}
    s = "dam_spp_bus"
    m = _market("ercot", "America/Chicago", ("ERCOT",),
                [_c("energy", s, "System Lambda")],
                {"source": s, "price": "LMP", "implied": "congestion"},
                {"offset": True, "losses": False}, ref="N00")
    E, C = w.energy(), w.congestion()
    # the distributed-load reference drifts with the shadow prices (a common Σ a_k μ_k, at most a few cents)
    drift = w.mu @ np.array([0.0001, -0.00015, 0.0002])
    lmp = E + C + drift[:, None]
    for d in ERCOT_DEAD:
        lmp[:, w.locations.index(d)] = E[:, w.locations.index(d)]
    df = _frame(w, {"LMP": lmp, "System Lambda": E}, location="Electrical Bus")
    # HB_TEST averages two hub buses, each the average of its energized electrical buses
    hb1 = Aggregate.equal("HB_TEST_HB1", ["N02", "N03", "N08"], drop_deenergized=True)
    hb2 = Aggregate.equal("HB_TEST_HB2", ["N04", "N09"], drop_deenergized=True)
    hub = Aggregate.equal("HB_TEST", ["HB_TEST_HB1", "HB_TEST_HB2"], drop_deenergized=True)
    live1 = lmp[:, [w.locations.index(x) for x in ("N02", "N03")]].mean(axis=1)
    live2 = lmp[:, w.locations.index("N04")]
    hub_rows = pd.DataFrame({"interval_end": np.array(w.intervals, dtype=object), "Electrical Bus": "HB_TEST",
                             "LMP": np.round((live1 + live2) / 2, 2), "System Lambda": np.round(E[:, 0], 2)})
    df = pd.concat([df, hub_rows], ignore_index=True)
    return Case("ercot", m, s, df, _constraints(w), w, aggregates=(hb1, hb2, hub),
                unconstrained=_unconstrained(w), e1={"exclude_locations": ERCOT_DEAD + ("HB_TEST",)})


def ercot_dam_projection(seed: int = 18) -> tuple[Case, np.ndarray]:
    """ERCOT's DAM: more binding constraints (30) than hours (24); a noisy prior and the projection."""
    rng = np.random.default_rng(seed)
    w = world(seed=seed, n=12, k=30, T=24, loss=False)
    w.lam["ERCOT"] = w.lam.pop("A")
    w.area = {loc: "ERCOT" for loc in w.locations}
    w.mu = np.round(rng.uniform(0, 60, w.mu.shape) * (rng.random(w.mu.shape) < 0.5), 2)
    s = "dam_spp_bus"
    m = _market("ercot", "America/Chicago", ("ERCOT",), [_c("energy", s, "System Lambda")],
                {"source": s, "price": "LMP", "implied": "congestion"},
                {"method": "projection", "losses": False})
    E, C = w.energy(), w.congestion()
    df = _frame(w, {"LMP": E + C, "System Lambda": E}, location="Electrical Bus")
    prior = w.sf + rng.normal(0, 0.05, w.sf.shape)
    return Case("ercot-dam", m, s, df, _constraints(w), w), prior


CASES: dict[str, Callable[[], Case]] = {"ercot": ercot, "pjm": pjm, "miso": miso, "spp": spp, "nyiso": nyiso,
                                        "caiso": caiso, "ieso": ieso}


def case(name: str) -> Case:
    return CASES[name]()


# ---- broken fixtures ------------------------------------------------------------------------------------------------
def _miso_typo() -> Case:
    c = miso()
    c.frame.loc[17, "MCC"] += 0.25
    return replace(c, rung="E0", expect="identity: 1 of 480 rows break LMP = MEC + MLC + MCC")


def _pjm_hub_weights() -> Case:
    c = pjm()
    return replace(c, aggregates=(Aggregate.equal("WESTERN HUB", ["N02", "N03", "N04", "N05"]),), rung="E0",
                   expect="aggregate WESTERN HUB: recomputed from 4 members misses the published")


def _spp_area() -> Case:
    c = spp()
    locs = tuple(Location(x.id, x.kind, "SWPP") if x.id == "N01" else x for x in c.market.locations)  # N01 is SWPW
    return replace(c, market=replace(c.market, locations=locs), rung="E0",
                   expect="energy: 48 of 96 area-intervals have more than one energy price")


def _nyiso_no_sign_adapter() -> Case:
    c = nyiso(cong_sign=1)
    return replace(c, rung="E0", expect="flipping the sign of 'congestion'")


def _caiso_no_ghg() -> Case:
    c = caiso(ghg=False)
    return replace(c, rung="E0", expect="break LMP = MCE + MCL + MCC")


def _ieso_unclipped() -> Case:
    c = ieso(clip=False)
    return replace(c, rung="E0", expect="bounds: ")


def _ercot_energized() -> Case:
    c = ercot()
    aggs = tuple(Aggregate(a.id, a.members) for a in c.aggregates)  # de-energized buses kept in the averages
    return replace(c, aggregates=aggs, rung="E0", expect="set drop_deenergized")


def _ercot_lambda_identity() -> Case:
    c = ercot()
    t = c.unconstrained[2]
    i = c.frame.index[(c.frame.interval_end == t) & (c.frame["Electrical Bus"] == "N05")][0]
    c.frame.loc[i, "LMP"] += 0.37
    return replace(c, rung="E0", expect="unconstrained: in 12 intervals with no binding constraint, 1 of")


def _miso_topology_change() -> Case:
    c = miso()
    w = c.world
    sf2 = w.sf.copy()
    sf2[:, 0] = -sf2[:, 0] + 0.2  # constraint C0's shift factors change halfway (an outage)
    sf2[0] = 0.0
    C = -w.mu @ w.sf.T
    C[24:] = -w.mu[24:] @ sf2.T
    E, L = w.energy(), w.loss()
    df = _frame(w, {"MEC": E, "MLC": L, "MCC": C, "LMP": E + L + C})
    return replace(c, frame=df, rung="E1", expect="the single-constraint read-off varies beyond rounding")


def _nyiso_shadow_sign() -> Case:
    c = nyiso()
    m = replace(c.market, ladder=(c.market.ladder[0], Rung("E1", "m", "b", config={"shadow_sign": 1})))
    return replace(c, market=m, rung="E1", expect="needs shadow_sign=-1")


def _pjm_missing_constraint() -> Case:
    c = pjm()
    return replace(c, constraints=_constraints(c.world, drop=("C2",)), rung="E1",
                   expect="congestion: held-out residual")


def _spp_underdetermined() -> Case:
    w = world(seed=19, k=8, T=8, areas=("SWPP", "SWPW"))
    w.mu = np.round(np.random.default_rng(3).uniform(5, 50, w.mu.shape), 2)
    c = spp()
    s = c.source
    E, L, C = w.energy(), w.loss(), w.congestion()
    df = _frame(w, {"MEC": E, "MLC": L, "MCC": C, "LMP": E + L + C})
    locs = tuple(Location(loc, "node", w.area[loc]) for loc in w.locations)
    return replace(c, market=replace(c.market, locations=locs), frame=df, constraints=_constraints(w), world=w,
                   rung="E1", expect="are not identified (rank 6 of 8")


def _ieso_clipped_kept() -> Case:
    c = ieso()
    return replace(c, e1={"exclude": "none"}, rung="E1", expect="congestion: held-out residual")


def _caiso_flow_dependent_losses() -> Case:
    c = caiso()
    w = c.world
    rng = np.random.default_rng(8)
    ell_t = w.ell[None, :] * (1 + rng.uniform(-0.8, 0.8, (len(w.intervals), 1)))  # losses follow the flows
    E, C = w.energy(), w.congestion()
    L = -E * ell_t
    g = c.frame.loc[c.frame.location.isin(w.locations), "MGHG"].to_numpy().reshape(len(w.intervals), -1)
    df = _frame(w, {"MCE": E, "MCL": L, "MCC": C, "MGHG": g, "LMP": E + L + C + g})
    return replace(c, frame=df, aggregates=(), rung="E1", expect="losses: held-out residual")


def _ercot_dam_regression() -> Case:
    c, _ = ercot_dam_projection()
    m = replace(c.market, ladder=(c.market.ladder[0], Rung("E1", "m", "b", config={"losses": False})))
    return replace(c, market=m, rung="E1", expect="use a prior and the projection")


BROKEN: dict[str, Callable[[], Case]] = {
    "miso-identity-typo": _miso_typo, "pjm-hub-weights": _pjm_hub_weights, "spp-wrong-area": _spp_area,
    "nyiso-no-sign-adapter": _nyiso_no_sign_adapter, "caiso-missing-ghg": _caiso_no_ghg,
    "ieso-unclipped": _ieso_unclipped, "ercot-deenergized-kept": _ercot_energized,
    "ercot-lambda-identity": _ercot_lambda_identity,
    "miso-topology-change": _miso_topology_change, "nyiso-shadow-sign": _nyiso_shadow_sign,
    "pjm-missing-constraint": _pjm_missing_constraint, "spp-underdetermined": _spp_underdetermined,
    "ieso-clipped-kept": _ieso_clipped_kept, "caiso-flow-dependent-losses": _caiso_flow_dependent_losses,
    "ercot-dam-regression": _ercot_dam_regression,
}


def location_col(c: Case) -> str:
    return {"nyiso": "PTID Name", "ercot": "Electrical Bus", "ercot-dam": "Electrical Bus"}.get(c.name, "location")


def run_e0(c: Case):
    from chatlmp_markets.backcast import E0Spec, check_e0, e0_spec

    spec = replace(e0_spec(c.market), location=location_col(c))
    return check_e0(c.market, spec, c.frame, aggregates=c.aggregates, unconstrained=c.unconstrained)


def run_e1(c: Case, e0=None, **kw: Any):
    from chatlmp_markets.backcast import check_e1, e1_spec

    e0 = e0 or run_e0(c)
    extra = dict(c.e1)
    canon = e0.canonical
    exclude = None
    drop = extra.pop("exclude_locations", ())
    if drop:
        canon = canon[~canon.location.isin(drop)]
    if extra.pop("exclude", None) == "none":
        exclude = pd.Series(False, index=canon.index)
    elif drop:
        exclude = e0.clipped.loc[canon.index]
    return check_e1(c.market, e1_spec(c.market), canon if drop or exclude is not None else e0, c.constraints,
                    exclude=exclude, **extra, **kw)
