"""The reserve framework: products, requirement rows over product sets × location sets,
step demand curves, per-resource caps, energy–reserve coupling, ramp sharing, deliverability scenario rows, and the
clearing prices.

    Σ_{i∈loc(r)} Σ_{p∈prod(r)} r_ip + Σ_k v_rk − Σ_k b_rk ≥ Q_r     (a minimum; ≤ Q_r + Σ v_rk for a maximum)   (σ_r)
    p_i + Σ_{p up, online} r_ip ≤ hi_i·u_i;   p_i − Σ_{p down, online} r_ip ≥ lo_i·u_i                     (coupling)
    r_ip ≤ mw_ip·u_i (online),  r_ip ≤ offline_mw_ip·(1 − u_i) (offline);  Σ_{p∈S} r_ip ≤ cap                (caps)
    max(0, ±(p_i − prior_i))/T_e + (1 − s)·Σ_{p∈S} r_ip/T_p ≤ rate_i                                        (ramp sharing)
    Σ_i SF_ki·inj_i + Σ_i Σ_{p∈S} δ_s·dir_p·SF_ki·r_ip + ... ≤ Lim_k        (scenario s: a copy of row k)    (μ_k@s)

    MCP_ip = Σ_{r ∋ p, loc(r) ∋ i} σ_r  −  Σ_{scenario rows k@s, p ∈ S_s} δ_s·dir_p·SF_ki·μ_k@s

**Products** are `model.Product` records (direction, response time, online and offline, duration, mileage). A
resource offers a product with a `ReserveOffer`: its capability online (`mw`) and offline (`offline_mw`), a $/MW price
per hour, and, for a mileage product, a mileage price times the expected movement per MW (`mileage_ratio`), which is
how markets fold regulation mileage into the capacity clearing.

**Resources** are the problem's offers (generators) and bids (dispatchable load). A resource without a commitment
column (an offer without a `ThreePart`, or a bid) is online; a three-part offer that is `"off"` is offline; a `"free"`
or `"on"` one carries both an online award (≤ `mw`·u) and an offline award (≤ `offline_mw`·(1 − u)), each only for
products that allow it. Online awards are coupled to the energy dispatch (up products need headroom below the
maximum, down products room above the minimum, and a symmetric product, which a resource must be able to provide both
ways, needs both); offline awards are not (the unit is off). A load resource gives up reserve by consuming less and
down reserve by consuming more.

**Requirements** (`ReserveRequirement`) are rows over a set of products in a set of nodes (a location set resolved to
its nodes: `location_nodes`). A higher-quality product counts toward every requirement whose set contains it, so
prices cascade: with PJM's sets {SR}, {SR, NSR}, {SR, NSR, SEC}, SRMCP = σ_SR + σ_PR + σ_30 ≥ NSRMCP = σ_PR + σ_30 ≥
SecRMCP = σ_30. A zone's row and its area's row are separate rows over nested node sets, so a zone resource's price
is the sum of both duals: NYISO's NYC within SENY within EAST within NYCA, PJM's sub-zone counting toward the RTO,
SPP's balancing-area and zone curves that add. A maximum (SPP's zone deliverability limit) has a dual ≤ 0 and lowers
the price inside the zone. `share_cap` limits what one resource contributes to a row to a share of its quantity
(MISO's per-resource cap).

**Demand curves** (`DemandCurve`) are steps around the requirement quantity Q, in MW or as shares of Q:
- `violation`: priced steps for being short of a minimum (from Q downward: the first step prices the first MW short;
  NYISO's 30-minute staircase) or over a maximum; prices must not decrease along it. A width of `inf` is "the rest":
  down to 0 MW for a minimum, unbounded for a maximum. MW not covered by any step are hard.
- `beyond` (minimums): demand above Q at prices that do not increase (PJM's second step, $300 for 190 MW beyond the
  reliability requirement; the tail of ERCOT's ASDC).
`DemandCurve.from_demand(steps, Q)` splits a curve written in demand order from 0 MW (the core's
`engine/reserves.demand_steps`) at Q.
A requirement without a curve is hard.

**Ramp sharing** (`RampShare`, SPP IMP §4.1.6): reserves of the products in `products` and the energy move share a
resource's ramp rate; a share s lets reserves use the ramp the energy move already took, so the reserve term is
scaled by (1 − s). SPP's example (Exhibit 4-3): 10 MW/min, energy 30 MW up in 5 min, spin over 10 min, s = 20%: spin
≤ 40/0.8 = 50 MW. The energy term counts only a move in the reserves' direction (two rows: with and without it).

**Energy-limited resources** (`EnergyLimit`): Σ_{p} duration_h(p)·r_ip ≤ MWh over the products of one direction
(symmetric products count in both) that have a duration (storage holding reserve must be able to sustain it; CAISO's
state-of-charge rule). A product whose duration differs by market process is read for the limit's `process`.

**Deliverability scenarios** (`Scenario`; CAISO's imbalance-reserve deployment scenarios, MISO's post-deployment
constraints): copies of constraint rows in which the deploying products' awards inject at `factor` (δ; CAISO's
deployment factor, 45%) times their award, up products adding and down products withdrawing, against the row's own
shift factors (so the reference absorbs the deployment; a symmetric product has no one direction to deploy in and is
refused). The copies are ordinary rows of the problem: their duals
enter the congestion component of every LMP, as CAISO's and MISO's MCC do, and the reserve price at each node.

**The MCP** of a product at a node (`Solution.mcp`) is the sum above; `Solution.mcp_terms` lists its parts. Duals are
$/MW per hour (the objective is in $ per interval; rates are multiplied by `Problem.hours`). Every requirement dual
carries a penalty-priced flag: the curve's violation steps are in use, or a `beyond` step priced at the dual sets it
(partly bought, or unfilled with the requirement exactly met).
"""
from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from ..model._frozen import FrozenMap, ModelError, finish
from ..model.records import Product

if TYPE_CHECKING:  # pragma: no cover
    from .problem import Problem, Solution, _Run

TOL = 1e-6
Step = tuple[float, float]


class ReserveError(ModelError):
    """Reserve inputs that cannot be built into the clearing problem: unknown products or resources, bad curves."""


# ---- inputs --------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class DemandCurve:
    """Priced steps around a requirement's quantity (module docstring). Steps are `(width, $/MW)`; widths are MW
    (`basis="mw"`) or shares of the quantity (`"share"`)."""

    violation: tuple[Step, ...] = ()
    beyond: tuple[Step, ...] = ()
    basis: Literal["mw", "share"] = "mw"

    def __post_init__(self):
        object.__setattr__(self, "violation", tuple(tuple(map(float, s)) for s in self.violation))
        object.__setattr__(self, "beyond", tuple(tuple(map(float, s)) for s in self.beyond))
        finish(self)
        for name in ("violation", "beyond"):
            for k, (w, pr) in enumerate(getattr(self, name)):
                if not math.isfinite(pr):
                    raise ReserveError(f"DemandCurve: {name} step {k} has price {pr}")
                if not w > 0 or (math.isinf(w) and (name == "beyond" or k != len(self.violation) - 1)):
                    raise ReserveError(f"DemandCurve: {name} step {k} has width {w}; widths are > 0, and only the "
                                       f"last violation step may be inf")
        v, b = self.violation, self.beyond
        if any(y[1] < x[1] - 1e-9 for x, y in zip(v, v[1:])):
            raise ReserveError("DemandCurve: violation prices decrease; an LP would take the cheaper step first")
        if any(y[1] > x[1] + 1e-9 for x, y in zip(b, b[1:])):
            raise ReserveError("DemandCurve: beyond prices increase; an LP would buy the dearer step first")
        if v and b and b[0][1] > v[0][1] + 1e-9:
            raise ReserveError("DemandCurve: the first beyond step is priced above the first violation step")

    def resolve(self, quantity: float, sense: Literal["min", "max"]) -> tuple[list[Step], list[Step]]:
        """(violation steps, beyond steps) in MW for a requirement of `quantity` MW."""
        scale = float(quantity) if self.basis == "share" else 1.0
        viol, acc = [], 0.0
        for w, pr in self.violation:
            if math.isinf(w):
                w = max(quantity - acc, 0.0) if sense == "min" else math.inf
            else:
                w = w * scale
                if sense == "min":
                    w = min(w, max(quantity - acc, 0.0))
            if w > TOL:
                viol.append((w, pr))
                acc += w
        if sense == "max" and self.beyond:
            raise ReserveError("DemandCurve: a maximum has no beyond steps")
        beyond = [(w * scale, pr) for w, pr in self.beyond if w * scale > TOL]
        return viol, beyond

    @classmethod
    def from_demand(cls, steps: Iterable[Step], quantity: float) -> DemandCurve:
        """A curve written in demand order from 0 MW (`(width MW, $/MW)`, prices not increasing; ERCOT's
        `demand_steps`), split at `quantity` into violation steps (the MW below it, nearest first) and beyond steps.
        The curve is the whole demand: MW of `quantity` it does not reach are a $0 violation step, not hard."""
        below, above, at = [], [], 0.0
        for w, pr in steps:
            w = float(w)
            if w <= 0:
                continue
            take = min(w, max(float(quantity) - at, 0.0))
            if take > 0:
                below.append((take, float(pr)))
            if w - take > 0:
                above.append((w - take, float(pr)))
            at += w
        if float(quantity) - at > TOL:
            below.append((float(quantity) - at, 0.0))
        return cls(tuple(reversed(below)), tuple(above))


@dataclass(frozen=True)
class ReserveOffer:
    """A resource's offer of one product: capability online (`mw`) and offline (`offline_mw`), $/MW per hour, and
    for a mileage product the mileage price ($/MW of movement) and the expected movement per MW of award."""

    resource: str
    product: str
    mw: float
    price: float = 0.0
    offline_mw: float = 0.0
    mileage_price: float = 0.0
    mileage_ratio: float = 0.0

    def __post_init__(self):
        finish(self)
        for n in ("mw", "price", "offline_mw", "mileage_price", "mileage_ratio"):
            v = getattr(self, n)
            if not (isinstance(v, (int, float)) and math.isfinite(v)):
                raise ReserveError(f"reserve offer {self.resource!r}/{self.product!r}: {n} = {v!r}")
        if self.mw < 0 or self.offline_mw < 0 or self.mileage_ratio < 0:
            raise ReserveError(f"reserve offer {self.resource!r}/{self.product!r}: capabilities and the mileage "
                               f"ratio are >= 0")

    def cost(self, product: Product) -> float:
        return self.price + (self.mileage_price * self.mileage_ratio if product.mileage else 0.0)


@dataclass(frozen=True)
class ReserveRequirement:
    """A requirement row (module docstring): `products` in `nodes` (None: every node of the problem), at least
    (`"min"`) or at most (`"max"`) `quantity` MW, priced by `curve` (None: hard). `location` names the location set
    for reports; `share_cap` caps each resource's contribution at that share of the quantity; `kind` is the data
    model's requirement kind."""

    id: str
    products: frozenset[str]
    sense: Literal["min", "max"]
    quantity: float
    curve: DemandCurve | None = None
    nodes: frozenset[str] | None = None
    location: str = ""
    share_cap: float | None = None
    kind: Literal["cumulative", "zonal", "deliverability", "scenario"] = "cumulative"

    def __post_init__(self):
        if isinstance(self.products, str):
            raise ReserveError(f"requirement {self.id!r}: products must be a set of product ids, not a string")
        object.__setattr__(self, "products", frozenset(self.products))
        if self.nodes is not None:
            if isinstance(self.nodes, str):
                raise ReserveError(f"requirement {self.id!r}: nodes must be a set of node ids, not a string")
            object.__setattr__(self, "nodes", frozenset(self.nodes))
        finish(self)
        if not self.products:
            raise ReserveError(f"requirement {self.id!r}: names no product")
        if not (math.isfinite(self.quantity) and self.quantity >= 0):
            raise ReserveError(f"requirement {self.id!r}: quantity {self.quantity} must be finite and >= 0")
        if self.share_cap is not None and not 0 < self.share_cap <= 1:
            raise ReserveError(f"requirement {self.id!r}: share_cap must be in (0, 1]")
        if self.kind == "scenario":
            raise ReserveError(f"requirement {self.id!r}: a scenario is a `Scenario`, not a requirement row")
        if self.curve is not None:
            self.curve.resolve(self.quantity, self.sense)  # validate now


@dataclass(frozen=True)
class ResourceCap:
    """Σ over `products` of one resource's awards (online and offline) ≤ `mw`: a capability shared by several
    products (a 10-minute ramp capability shared by spinning and non-synchronized reserve)."""

    id: str
    resource: str
    products: frozenset[str]
    mw: float

    def __post_init__(self):
        object.__setattr__(self, "products", frozenset(self.products))
        finish(self)
        if not (math.isfinite(self.mw) and self.mw >= 0):
            raise ReserveError(f"resource cap {self.id!r}: mw must be finite and >= 0")


@dataclass(frozen=True)
class RampShare:
    """A ramp-sharing row (module docstring): `rate` MW/min shared by the awards of `products` (each over its
    minutes: `products` maps product → minutes, or is a set of products, each over its `response_min`) and, when
    `energy_minutes` is given, the energy move from `prior` MW over that many minutes in `direction`; `share` is
    the sharing parameter s in [0, 1]."""

    id: str
    resource: str
    rate: float
    products: Mapping[str, float] | frozenset[str]
    share: float = 0.0
    direction: Literal["up", "down"] = "up"
    energy_minutes: float | None = None
    prior: float = 0.0

    def __post_init__(self):
        if not isinstance(self.products, Mapping):
            object.__setattr__(self, "products", frozenset(self.products))
        finish(self)
        if not 0 <= self.share <= 1:
            raise ReserveError(f"ramp share {self.id!r}: share must be in [0, 1]")
        if not (math.isfinite(self.rate) and self.rate >= 0):
            raise ReserveError(f"ramp share {self.id!r}: rate must be finite and >= 0")
        if self.energy_minutes is not None and not self.energy_minutes > 0:
            raise ReserveError(f"ramp share {self.id!r}: energy_minutes must be > 0")


@dataclass(frozen=True)
class EnergyLimit:
    """Σ duration·r_ip ≤ `mwh` over the resource's products of `direction`, and its symmetric products, that have a
    duration. `process` picks the market process for products whose duration differs by process
    (`Product.duration_in`); such a product needs it unless it also has a `duration_h`."""

    id: str
    resource: str
    mwh: float
    direction: Literal["up", "down"] = "up"
    process: str | None = None

    def __post_init__(self):
        finish(self)
        if not (math.isfinite(self.mwh) and self.mwh >= 0):
            raise ReserveError(f"energy limit {self.id!r}: mwh must be finite and >= 0")


@dataclass(frozen=True)
class Scenario:
    """A deliverability scenario (module docstring): `products` deploy at `factor` of their awards from resources at
    `nodes` (None: every node); `rows` are the constraint rows copied (None: every constraint row the problem has
    when the scenario is added). A copy is `<row id>@<scenario id>`; `limits` overrides a copy's (upper, lower),
    `cls` and `penalty` its penalty lookup."""

    id: str
    products: frozenset[str]
    factor: float
    rows: tuple[str, ...] | None = None
    nodes: frozenset[str] | None = None
    limits: Mapping[str, tuple[float | None, float | None]] = field(default_factory=FrozenMap)
    cls: str | None = None
    penalty: str | None = None

    def __post_init__(self):
        object.__setattr__(self, "products", frozenset(self.products))
        if self.nodes is not None:
            object.__setattr__(self, "nodes", frozenset(self.nodes))
        finish(self)
        if not self.products:
            raise ReserveError(f"scenario {self.id!r}: names no product")
        if not (math.isfinite(self.factor) and self.factor > 0):
            raise ReserveError(f"scenario {self.id!r}: factor must be finite and > 0")


# ---- the book the problem keeps ------------------------------------------------------------------------------------
class Reserves:
    """The reserve inputs of one `Problem` (`Problem.reserves`), filled by the problem's `add_*` methods."""

    def __init__(self):
        self.products: dict[str, Product] = {}
        self.offers: dict[tuple[str, str], ReserveOffer] = {}
        self.requirements: dict[str, ReserveRequirement] = {}
        self.caps: dict[str, ResourceCap] = {}
        self.ramps: dict[str, RampShare] = {}
        self.energy: dict[str, EnergyLimit] = {}
        self.scenarios: dict[str, Scenario] = {}
        self.copies: dict[str, tuple[str, str]] = {}  # scenario row id -> (scenario id, copied row id)

    def __bool__(self) -> bool:
        return bool(self.offers or self.requirements)

    def copy(self) -> Reserves:
        """The same inputs in new collections (`Problem.copy`)."""
        r = Reserves()
        for name in ("products", "offers", "requirements", "caps", "ramps", "energy", "scenarios", "copies"):
            setattr(r, name, dict(getattr(self, name)))
        return r

    def forget(self, resource: str) -> None:
        """Drop every input that names `resource` (`Problem.remove_offer`; an undone reliability deployment)."""
        self.offers = {k: v for k, v in self.offers.items() if k[0] != resource}
        self.caps = {k: v for k, v in self.caps.items() if v.resource != resource}
        self.ramps = {k: v for k, v in self.ramps.items() if v.resource != resource}
        self.energy = {k: v for k, v in self.energy.items() if v.resource != resource}

    # -- adding (validated against the problem) --------------------------------------------------------------------
    def add_product(self, p: Problem, product: Product) -> Product:
        if not isinstance(product, Product):
            raise ReserveError(f"{product!r} is not a model.Product")
        if product.id in self.products:
            raise ReserveError(f"product {product.id!r} is defined twice")
        self.products[product.id] = product
        return product

    def _product(self, pid: str, who: str) -> Product:
        pr = self.products.get(pid)
        if pr is None:
            raise ReserveError(f"{who}: unknown product {pid!r} (add it with Problem.add_product)")
        return pr

    def _resource(self, p: Problem, rid: str, who: str):
        o, b = p.offers.get(rid), p.bids.get(rid)
        if o is None and b is None:
            raise ReserveError(f"{who}: unknown resource {rid!r} (an offer or bid of the problem)")
        return ("offer", o) if o is not None else ("bid", b)

    def add_offer(self, p: Problem, ro: ReserveOffer) -> ReserveOffer:
        who = f"reserve offer {ro.resource!r}/{ro.product!r}"
        if (ro.resource, ro.product) in self.offers:
            raise ReserveError(f"{who} is defined twice")
        pr = self._product(ro.product, who)
        kind, res = self._resource(p, ro.resource, who)
        if ro.offline_mw > 0 and not pr.offline:
            raise ReserveError(f"{who}: product {pr.id!r} cannot be provided offline")
        if ro.mw > 0 and not pr.online:
            raise ReserveError(f"{who}: product {pr.id!r} cannot be provided online; give offline_mw")
        if ro.offline_mw > 0 and (kind == "bid" or res.three_part is None):
            raise ReserveError(f"{who}: offline capability needs a three-part offer (a commitment to be off)")
        if ro.mileage_price and not pr.mileage:
            raise ReserveError(f"{who}: product {pr.id!r} has no mileage")
        self.offers[(ro.resource, ro.product)] = ro
        return ro

    def add_requirement(self, p: Problem, req: ReserveRequirement) -> ReserveRequirement:
        if req.id in self.requirements:
            raise ReserveError(f"requirement {req.id!r} is defined twice")
        for pid in req.products:
            self._product(pid, f"requirement {req.id!r}")
        for n in req.nodes or ():
            if n not in p.nodes:
                raise ReserveError(f"requirement {req.id!r}: unknown node {n!r}")
        if req.nodes is not None and not req.nodes and req.sense == "min" and req.quantity > 0:
            # nothing can count toward it, so it can only clear short at its curve's price: a phantom shortage (a
            # location set with no members listed, no dated members row and no child sets: `location_nodes`)
            raise ReserveError(f"requirement {req.id!r}: a {req.quantity:g} MW minimum over no node "
                               f"(location {req.location!r} resolves to no node of the problem)")
        self.requirements[req.id] = req
        return req

    def add_cap(self, p: Problem, cap: ResourceCap) -> ResourceCap:
        if cap.id in self.caps:
            raise ReserveError(f"resource cap {cap.id!r} is defined twice")
        self._resource(p, cap.resource, f"resource cap {cap.id!r}")
        for pid in cap.products:
            self._product(pid, f"resource cap {cap.id!r}")
        self.caps[cap.id] = cap
        return cap

    def add_ramp(self, p: Problem, rs: RampShare) -> RampShare:
        if rs.id in self.ramps:
            raise ReserveError(f"ramp share {rs.id!r} is defined twice")
        kind, _ = self._resource(p, rs.resource, f"ramp share {rs.id!r}")
        if kind == "bid" and rs.energy_minutes is not None:
            raise ReserveError(f"ramp share {rs.id!r}: an energy term is for offers, not bids")
        for pid in rs.products:
            pr = self._product(pid, f"ramp share {rs.id!r}")
            if pr.direction != rs.direction:
                raise ReserveError(f"ramp share {rs.id!r}: product {pid!r} is a {pr.direction} product")
            if self._minutes(rs, pid) <= 0:
                raise ReserveError(f"ramp share {rs.id!r}: product {pid!r} needs a response time > 0")
        self.ramps[rs.id] = rs
        return rs

    def _minutes(self, rs: RampShare, pid: str) -> float:
        if isinstance(rs.products, Mapping):
            return float(rs.products[pid])
        minutes = self.products[pid].response_min
        if minutes is None:
            raise ReserveError(f"ramp share {rs.id!r}: product {pid!r} has no response window; give its minutes in "
                               f"`products` ({{product: minutes}})")
        return float(minutes)

    def add_energy(self, p: Problem, el: EnergyLimit) -> EnergyLimit:
        if el.id in self.energy:
            raise ReserveError(f"energy limit {el.id!r} is defined twice")
        self._resource(p, el.resource, f"energy limit {el.id!r}")
        self.energy[el.id] = el
        return el

    def add_scenario(self, p: Problem, sc: Scenario) -> list:
        from .constraints import Row

        if sc.id in self.scenarios:
            raise ReserveError(f"scenario {sc.id!r} is defined twice")
        for pid in sc.products:
            if self._product(pid, f"scenario {sc.id!r}").direction == "symmetric":
                raise ReserveError(f"scenario {sc.id!r}: product {pid!r} is symmetric, so its award has no one "
                                   "direction to deploy in")
        for n in sc.nodes or ():
            if n not in p.nodes:
                raise ReserveError(f"scenario {sc.id!r}: unknown node {n!r}")
        base = [r for r in p.rows.values() if r.kind == "constraint" and r.id not in self.copies] \
            if sc.rows is None else [p.rows[k] if k in p.rows else _missing(sc, k) for k in sc.rows]
        if sc.rows is not None:
            for r in base:
                if r.kind != "constraint" or r.id in self.copies:
                    raise ReserveError(f"scenario {sc.id!r}: row {r.id!r} is not a network constraint row")
        for k in sc.limits:
            if k not in {r.id for r in base}:
                raise ReserveError(f"scenario {sc.id!r}: limits for row {k!r}, which it does not copy")
        self.scenarios[sc.id] = sc
        out = []
        for r in base:
            up, lo = sc.limits.get(r.id, (r.upper, r.lower))
            c = Row(f"{r.id}@{sc.id}", dict(r.nodes), up, lower=lo, links=dict(r.links), f0=r.f0, kind="constraint",
                    cls=sc.cls if sc.cls is not None else r.cls, kv=r.kv,
                    facility=None if r.facility is None else f"{r.facility}@{sc.id}",
                    penalty=sc.penalty if sc.penalty is not None else r.penalty, hard=r.hard, component=r.component)
            p.add_row(c)
            self.copies[c.id] = (sc.id, r.id)
            out.append(c)
        return out

    # -- the resource side -----------------------------------------------------------------------------------------
    def node_of(self, p: Problem, rid: str) -> str:
        return (p.offers[rid] if rid in p.offers else p.bids[rid]).node

    def contains(self, p: Problem, req: ReserveRequirement, rid: str, pid: str) -> bool:
        return pid in req.products and (req.nodes is None or self.node_of(p, rid) in req.nodes)

    def deploy(self, p: Problem, row_id: str, rid: str, pid: str) -> float:
        """The coefficient of resource `rid`'s award of `pid` in a scenario row copy (0 when it does not deploy)."""
        sid, _ = self.copies[row_id]
        sc = self.scenarios[sid]
        node = self.node_of(p, rid)
        if pid not in sc.products or (sc.nodes is not None and node not in sc.nodes):
            return 0.0
        sf = p.rows[row_id].nodes.get(node, 0.0)
        return sc.factor * (1.0 if self.products[pid].direction == "up" else -1.0) * sf

    # -- building into a run -----------------------------------------------------------------------------------------
    def build(self, run: _Run) -> None:
        """Add the reserve columns and rows to a run being built (`problem._Run.build`, after its network rows)."""
        if not self:
            return
        from .problem import _Col

        p, h = run.p, run.p.hours
        inf = math.inf
        awards: dict[tuple[str, str], list[tuple[int, str]]] = {}  # (resource, product) -> [(column, "on"/"off")]
        by_res: dict[str, list[tuple[str, int, str]]] = {}         # resource -> [(product, column, mode)]
        for (rid, pid), ro in self.offers.items():
            kind, res = self._resource(p, rid, "")
            pr = self.products[pid]
            tp = res.three_part if kind == "offer" else None
            u = run.u_of.get(rid)
            modes = []
            if tp is None:
                if pr.online and ro.mw > 0:
                    modes.append(("on", ro.mw, None))
            elif tp.status == "off":
                if pr.offline and ro.offline_mw > 0:
                    modes.append(("off", ro.offline_mw, None))
            else:
                if pr.online and ro.mw > 0:
                    modes.append(("on", ro.mw, u))
                if pr.offline and ro.offline_mw > 0 and tp.status != "on":
                    modes.append(("off", ro.offline_mw, u))
            for mode, cap, ucol in modes:
                j = run._col(_Col(f"res:{rid}:{pid}:{mode}", "res", f"{rid}|{pid}", ro.cost(pr), 0.0, 0.0,
                                  cap if ucol is None else inf, [], scale=h))
                if ucol is not None:
                    name = run._row(f"r{mode}:{rid}:{pid}", -inf, 0.0 if mode == "on" else cap)
                    run.cols[j].entries.append((name, 1.0))
                    run.cols[ucol].entries.append((name, -cap if mode == "on" else cap))
                awards.setdefault((rid, pid), []).append((j, mode))
                by_res.setdefault(rid, []).append((pid, j, mode))
        run.res_cols = awards
        # requirement rows, with their demand-curve columns
        run.req_viol, run.req_beyond = {}, {}
        for req in self.requirements.values():
            name = f"req:{req.id}"
            q = req.quantity
            if req.sense == "min":
                run._row(name, q, inf, ("requirement", req.id))
            else:
                run._row(name, -inf, q, ("requirement", req.id))
            members: dict[str, list[int]] = {}
            for (rid, pid), cols in awards.items():
                if self.contains(p, req, rid, pid):
                    for j, _ in cols:
                        run.cols[j].entries.append((name, 1.0))
                        members.setdefault(rid, []).append(j)
            viol, beyond = req.curve.resolve(q, req.sense) if req.curve is not None else ([], [])
            sgn = 1.0 if req.sense == "min" else -1.0
            run.req_viol[req.id] = [(run._col(_Col(f"rviol:{req.id}:{k}", "rviol", req.id, pr, 0.0, 0.0, w,
                                                   [(name, sgn)], scale=h)), w, pr) for k, (w, pr) in enumerate(viol)]
            run.req_beyond[req.id] = [(run._col(_Col(f"rbeyond:{req.id}:{k}", "rbeyond", req.id, -pr, 0.0, 0.0, w,
                                                     [(name, -1.0)], scale=h)), w, pr)
                                      for k, (w, pr) in enumerate(beyond)]
            if req.share_cap is not None:
                for rid, js in members.items():
                    r2 = run._row(f"rshare:{req.id}:{rid}", -inf, req.share_cap * q)
                    for j in js:
                        run.cols[j].entries.append((r2, 1.0))
        # energy–reserve coupling (online awards only)
        for rid, items in by_res.items():
            up = [j for pid, j, m in items if m == "on" and self.products[pid].direction in ("up", "symmetric")]
            dn = [j for pid, j, m in items if m == "on" and self.products[pid].direction in ("down", "symmetric")]
            if not (up or dn):
                continue
            if rid in p.offers:
                o = p.offers[rid]
                segs = run.seg_of.get(rid, [])
                u = run.u_of.get(rid)
                if up:
                    if u is None:
                        r2 = run._row(f"rup:{rid}", -inf, o.hi - o.lo)
                    else:
                        r2 = run._row(f"rup:{rid}", -inf, 0.0)
                        run.cols[u].entries.append((r2, -(o.hi - o.lo)))
                    for j in segs + up:
                        run.cols[j].entries.append((r2, 1.0))
                if dn:
                    r2 = run._row(f"rdn:{rid}", 0.0, inf)
                    for j in segs:
                        run.cols[j].entries.append((r2, 1.0))
                    for j in dn:
                        run.cols[j].entries.append((r2, -1.0))
            else:
                b = p.bids[rid]
                segs = run.bid_of.get(rid, [])
                if up:
                    r2 = run._row(f"rup:{rid}", 0.0, inf)
                    for j in segs:
                        run.cols[j].entries.append((r2, 1.0))
                    for j in up:
                        run.cols[j].entries.append((r2, -1.0))
                if dn:
                    r2 = run._row(f"rdn:{rid}", -inf, b.hi - b.min_mw)
                    for j in segs + dn:
                        run.cols[j].entries.append((r2, 1.0))
        # shared capabilities
        for cap in self.caps.values():
            r2 = run._row(f"rcap:{cap.id}", -inf, cap.mw)
            for pid in cap.products:
                for j, _ in awards.get((cap.resource, pid), ()):
                    run.cols[j].entries.append((r2, 1.0))
        # ramp sharing
        for rs in self.ramps.values():
            terms = [(j, (1.0 - rs.share) / self._minutes(rs, pid))
                     for pid in rs.products for j, _ in awards.get((rs.resource, pid), ())]
            r_res = run._row(f"ramp:{rs.id}:reserve", -inf, rs.rate)
            for j, c in terms:
                run.cols[j].entries.append((r_res, c))
            if rs.energy_minutes is None:
                continue
            o = p.offers[rs.resource]
            s = 1.0 if rs.direction == "up" else -1.0
            te = rs.energy_minutes
            u = run.u_of.get(rs.resource)
            tp = o.three_part
            # s·(p − prior)/T_e + reserve terms ≤ rate, with p = lo + Σ seg (no commitment) or min·u + Σ seg
            if tp is not None and tp.status == "off":
                const = -s * rs.prior / te
            elif u is None:
                const = s * (o.lo - rs.prior) / te
            else:
                const = -s * rs.prior / te
            r_en = run._row(f"ramp:{rs.id}:energy", -inf, rs.rate - const)
            for j in run.seg_of.get(rs.resource, []):
                run.cols[j].entries.append((r_en, s / te))
            if u is not None:
                run.cols[u].entries.append((r_en, s * tp.min_mw / te))
            for j, c in terms:
                run.cols[j].entries.append((r_en, c))
        # energy-limited resources
        for el in self.energy.values():
            r2 = run._row(f"renergy:{el.id}", -inf, el.mwh)
            for (rid, pid), cols in awards.items():
                pr = self.products[pid]
                if rid != el.resource or pr.direction not in (el.direction, "symmetric"):
                    continue
                hours = pr.duration_in(el.process)
                if hours is None and pr.durations:
                    raise ReserveError(f"energy limit {el.id!r}: product {pid!r} has a duration per process "
                                       f"({', '.join(sorted(pr.durations))}), and the limit names none of them; "
                                       "set EnergyLimit.process")
                if hours is not None:
                    for j, _ in cols:
                        run.cols[j].entries.append((r2, float(hours)))
        # deliverability scenarios: deployed awards in the row copies
        for row_id in self.copies:
            name = f"row:{row_id}"
            for (rid, pid), cols in awards.items():
                c = self.deploy(p, row_id, rid, pid)
                if c != 0.0:
                    for j, _ in cols:
                        run.cols[j].entries.append((name, c))

    # -- reading a solution ----------------------------------------------------------------------------------------
    def collect(self, sol: Solution, disp: _Run, pr: _Run) -> None:
        """Awards, requirement duals and flags into a solution (`problem.Solution.of`)."""
        if not self:
            return
        h = sol.problem.hours
        xb = disp.x_base
        for key, cols in disp.res_cols.items():
            sol.reserve[key] = float(sum(xb[j] for j, _ in cols))
        for req in self.requirements.values():
            sig = float(pr.duals[f"req:{req.id}"]) / h
            sol.sigma[req.id] = sig
            sol.procured[req.id] = float(sum(sol.reserve[k] for k in disp.res_cols
                                             if self.contains(sol.problem, req, *k)))
            short = float(sum(xb[j] for j, _, _ in disp.req_viol[req.id]))
            sol.reserve_shortfall[req.id] = short
            pxb = pr.x_base
            curve_set = any(TOL < pxb[j] < w - TOL and abs(abs(sig) - p_) <= 1e-6
                            for j, w, p_ in pr.req_viol[req.id] + pr.req_beyond[req.id]) or \
                any(abs(abs(sig) - p_) <= 1e-6 for _, _, p_ in pr.req_beyond[req.id] if p_ > 0)  # an unfilled beyond step
            sol.penalty_priced[("requirement", req.id)] = bool(short > TOL or curve_set)

    def mcp_terms(self, sol: Solution, product: str, node: str) -> dict[tuple[str, str], float]:
        """The parts of a product's clearing price at a node: {("requirement", id): σ, ("constraint", copy): −c·μ}."""
        p = sol.problem
        if product not in self.products:
            raise ReserveError(f"unknown product {product!r}")
        if node not in p.nodes:
            raise ReserveError(f"unknown node {node!r}")
        out: dict[tuple[str, str], float] = {}
        for req in self.requirements.values():
            if product in req.products and (req.nodes is None or node in req.nodes):
                out[("requirement", req.id)] = sol.sigma.get(req.id, 0.0)
        sgn = 1.0 if self.products[product].direction == "up" else -1.0
        for row_id, (sid, _) in self.copies.items():
            sc = self.scenarios[sid]
            if product in sc.products and (sc.nodes is None or node in sc.nodes):
                c = sc.factor * sgn * p.rows[row_id].nodes.get(node, 0.0)
                if c != 0.0:
                    out[("constraint", row_id)] = -c * sol.mu.get(row_id, 0.0)
        return out


def _missing(sc: Scenario, k: str):
    raise ReserveError(f"scenario {sc.id!r}: unknown row {k!r} (add the network rows before the scenario)")


# ---- from the data model -------------------------------------------------------------------------------------------
def location_nodes(market, problem: Problem, *, listed: Mapping[str, Iterable[str]] | None = None, table=None,
                   interval_end=None, base: str | None = None, resolve=None) -> dict[str, frozenset[str]]:
    """Every area and location set of `market` as the problem's nodes. An area holds the nodes of that area; a
    location set holds the nodes `listed` for it (or its dated `members` key's value from `table` at the interval)
    and the nodes of every set within it. A set within an area must hold only that area's nodes.

    `resolve(text, interval_end)` reads `members` instead of the table (references: `series:`, `builder:`, as
    `links_from_market`). A family of regions (`LocationSet.family`) has no single node set: it is left out of the
    result unless `listed`."""
    listed = dict(listed or {})
    out: dict[str, frozenset[str]] = {}
    area_ids = {a.id for a in market.areas} | set(problem.areas)
    for a in area_ids:
        out[a] = frozenset(n for n, nd in problem.nodes.items() if nd.area == a)
    sets = {s.id: s for s in market.location_sets}
    own: dict[str, set[str]] = {}
    for sid, s in sets.items():
        if sid in listed:
            nodes = set(listed[sid])
        elif s.family:
            nodes = set()
        elif s.members is not None and resolve is not None:
            nodes = set(resolve(s.members, interval_end))
        elif s.members is not None and table is not None:
            nodes = set(table.at_interval(s.members, interval_end, base).value)
        else:
            nodes = set()
        unknown = nodes - set(problem.nodes)
        if unknown:
            raise ReserveError(f"location set {sid!r}: unknown nodes {sorted(unknown)[:5]}")
        own[sid] = nodes
    children: dict[str, list[str]] = {}
    for sid, s in sets.items():
        for parent in s.within:
            children.setdefault(parent, []).append(sid)

    def full(sid: str, seen: tuple = ()) -> set[str]:
        acc = set(own.get(sid, ()))
        for c in children.get(sid, ()):
            if c not in seen:
                acc |= full(c, seen + (sid,))
        return acc

    for sid, s in sets.items():
        if s.family and sid not in listed:
            continue
        nodes = full(sid)
        for parent in s.within:
            if parent in area_ids and not nodes <= out[parent]:
                raise ReserveError(f"location set {sid!r} sits within area {parent!r} but holds nodes outside it: "
                                   f"{sorted(nodes - out[parent])[:5]}")
        out[sid] = frozenset(nodes)
    for parent, kids in children.items():
        if parent in area_ids:
            continue
        if parent not in sets:
            raise ReserveError(f"location set {kids[0]!r} sits within {parent!r}, which is neither a set nor an area")
    return out


CurveSource = DemandCurve | Callable[[float], DemandCurve]


def requirements_from_market(market, table, interval_end, base: str, nodes: Mapping[str, frozenset[str]], *,
                             curves: Mapping[str, CurveSource] | None = None,
                             share_caps: Mapping[str, float] | None = None, resolve=None,
                             ) -> tuple[list[ReserveRequirement], list[Scenario]]:
    """The market's requirements at one interval: quantities resolved from the parameter table (or by
    `resolve(text, interval_end)`, for references, as `links_from_market`), location sets from `nodes`
    (`location_nodes`), curves from `curves` (a `DemandCurve`, or a builder called with the quantity). A
    `kind="scenario"` requirement becomes a `Scenario` whose deployment factor is its quantity's value.

    Two requirement shapes are refused rather than cleared wrongly: `kind="mileage"` (mileage here is a cost adder on
    the capacity offer, `ReserveOffer.mileage_price`; there are no mileage rows yet), and a requirement over a family
    of regions (`LocationSet.family`, one row per region: build those rows with `ReserveRequirement`)."""
    curves = curves or {}
    share_caps = share_caps or {}
    families = {s.id for s in market.location_sets if s.family}
    reqs, scens = [], []
    for r in market.requirements:
        if r.kind == "mileage":
            raise ReserveError(f"requirement {r.id!r}: the reserve framework has no mileage rows yet (mileage is a cost "
                               "adder, ReserveOffer.mileage_price)")
        if r.locations in families:
            raise ReserveError(f"requirement {r.id!r}: {r.locations!r} is a family of regions, which stands for one "
                               "row per region; build those rows with ReserveRequirement")
        q = float(resolve(r.quantity, interval_end) if resolve is not None
                  else table.at_interval(r.quantity, interval_end, base).value)
        if r.locations not in nodes:
            raise ReserveError(f"requirement {r.id!r}: location set {r.locations!r} has no nodes resolved")
        loc = nodes[r.locations]  # an empty set is kept here and refused where it would clear (add_requirement)
        if r.kind == "scenario":
            scens.append(Scenario(r.id, r.products, q, nodes=loc))
            continue
        cv = None
        if r.curve is not None:
            src = curves.get(r.curve)
            if src is None:
                raise ReserveError(f"requirement {r.id!r}: no demand curve {r.curve!r} was given")
            cv = src if isinstance(src, DemandCurve) else src(q)
        reqs.append(ReserveRequirement(r.id, r.products, r.sense, q, cv, nodes=loc, location=r.locations,
                                       share_cap=share_caps.get(r.id), kind=r.kind))
    return reqs, scens


def single_product(products: Iterable[str], quantity: Mapping[str, float], *,
                   curves: Mapping[str, DemandCurve] | None = None, nodes: frozenset[str] | None = None,
                   location: str = "") -> list[ReserveRequirement]:
    """One minimum per product over `nodes`: ERCOT's shape (no cascade, one system location, a curve per product)."""
    curves = curves or {}
    return [ReserveRequirement(p, frozenset({p}), "min", float(quantity.get(p, 0.0)), curves.get(p), nodes=nodes,
                               location=location) for p in products]


__all__ = ["DemandCurve", "EnergyLimit", "RampShare", "ReserveError", "ReserveOffer", "ReserveRequirement",
           "Reserves", "ResourceCap", "Scenario", "location_nodes", "requirements_from_market", "single_product"]
