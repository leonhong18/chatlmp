"""Network and aggregate-injection rows, soft constraints and penalty tables, and the relaxation strategies
(the row form of `model.InjectionRow`).

**A row** (`Row`) is a linear limit on net nodal injections and link flows:

    Σ_i SF_ki·inj_i + Σ_link SF_k,link·f_link + F0_k ≤ upper_k (+ slack)          (dual μ_k ≥ 0 when it binds)
                                                     ≥ lower_k (− slack)          (μ_k ≤ 0 when that side binds)

`kind="constraint"` rows are network rows (shift factors from the reconstructed network or inferred from prices,
`chatlmp_markets.infer`); their duals enter the congestion component. `kind="aggregate"` rows are aggregate-injection
rows (MISO's RDT, CAISO's GHG allocation, NYISO's DNI rows) whose duals η enter the component the row names. A row with
`capacity` (SPP's Instantaneous Load Capacity) is on committed capacity instead: Σ c_o·max_o·u_o over offers, its dual
in no price.
`F0` is flow the injections do not explain (the back-cast's reconciliation offset, a loop-flow forecast).

**Penalties.** A row is hard unless it is given a penalty, directly (`Row.penalty`, a `PenaltyClass` id) or through
the run's `PenaltyTable`: rules from (constraint class, kV tier) to a penalty class, first match wins, `"*"` matching
anything. `KvTiers` names the voltage bands (the core's `engine/scopf.kv_band` in ERCOT's bands, MISO's by-kV TCDCs).
A `PenaltyClass` (data model)
holds the banded steps:
- `bands`: `(from, $/MW)`, `from` in % overload of the limit (`basis="pct"`) or MW beyond it (`"margin_mw"`). Each
  band is a slack column priced at its $/MW, as wide as the gap to the next band's start; the last is unbounded. The
  first band must start at 0, and prices must not decrease (an LP would fill a cheaper later band first). On a
  two-sided row each side's percentage bands are a share of that side's own limit (`Row.side_limit`); a side
  limited to 0 MW has only its last band.
- **kV tiers.** A row with no `kv` has no tier: a table rule naming a tier never matches it, and the build refuses
  the row when the first rule its class reaches names one (`PenaltyTable.lookup`).
- `collective`: the steps apply once per facility (NYISO: one curve covers every contingency constraint on a
  facility together). Rows with the same `Row.facility` share one set of slack columns, so the facility pays for
  its largest violation once, and the sum of its rows' shadow prices is capped by the band price.
- `external`: the row is a market-to-market constraint priced at the other market's shadow price, named by
  a series key whose value the solve is given (`SolveOptions.external`). It has one unbounded slack at that price.
  Each such constraint has its own: `external["<series>@<row id>"]` (or `@<facility>`) prices that row, and the bare
  `external["<series>"]` is the value for rows not named (`external_key`).

**Penalty-priced flag.** Every row dual reports whether a penalty priced it (`penalty_priced`): its slack is in use,
or its shadow price has reached the price of its first band (the row binds where redispatch costs as much as
violating it). Balance rows do the same with their shortage and surplus prices: a balance flag reports the balance's own
penalty, and a row's penalty that moves λ is flagged on that row, so read both. A link's dual is flagged when it binds and
a penalty priced the balance at either end.

**Relaxation strategies** (`Relaxation`), applied between the dispatch solve and the pricing solve to the rows of the
classes they name (default: every soft row):
- `"raise_to_flow"` (SPP): a violated row's limit is raised to its solved flow; it binds there, priced at its
  first band's penalty whatever band the violation reached (under SPP's $1,500 VRL, a relaxed row prices at about its
  VRL).
  The raised limit sits 1e-4 MW below the flow, so the slack stays in use and the price is the penalty, not any
  value of the degenerate range a limit exactly at the flow leaves.
- `"over_relax"` (MISO): a violated row's limit is raised to its solved flow plus `over` (default 1%) of the
  flow, or of the violation with `over_of="violation"` (MISO's rule), so it no longer binds and its penalty does not
  set prices.
- `"bounded_slack"` (CAISO, BPM-MO §6.6.5.4, V107 p. 299: the pricing run keeps the scheduling run's relaxations
  as slack that may move only a little beyond that run's solution, and a relaxed constraint or an uneconomic
  adjustment is priced at its pricing penalty): every soft row keeps slack bounded to
  the scheduling run's MW plus `delta` (0 plus `delta` for a row it did not relax), priced at the pricing run's
  penalty table (CAISO's pricing parameters), and that LP's quantities are the pricing run's. A row the scheduling
  run relaxed is priced at the parameter: where its range binds (redispatch dearer than the parameter remains, which
  the range holds back), its dual is read from the same LP with that range lifted
  (`Solution.info["bounded_at_parameter"]`), not from the bound, which would price it near the scheduling penalty. A
  row the scheduling run did not relax stays priced by redispatch; when the pricing run uses all of its room, its
  price is set by what the room holds back, which can exceed the parameter. `Solution.info["bounded_full"]` names
  every row whose range the pricing run used up. With `also={"balance", "requirement"}` the areas' shortage and
  surplus and the requirements' violation steps are treated the same way: a balance short in the scheduling run
  prices at its pricing cap; one that was not keeps `delta` MW, so an offer above the cap can set its price (CAISO
  keeps the power balance parameter at or above the highest submitted energy bid, BPM-MO §6.6.5.4;
  `runs.CapRegime`).
"""
from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from ..model._frozen import FrozenMap, ModelError, finish
from ..model.records import PenaltyClass

TOL_MW = 1e-6


class ConstraintError(ModelError):
    """A row or penalty table that cannot be built into the clearing problem."""


@dataclass(frozen=True)
class KvTiers:
    """Voltage tiers: `(from kV, name)` ascending; a row's tier is the last whose start is at or below its kV.
    The core's `engine/scopf.kv_band` (ERCOT's bands) is
    `KvTiers(((0, "generic"), (2, "69 kV"), (100, "115-138 kV"), (200, "345 kV")))`."""

    tiers: tuple[tuple[float, str], ...]

    def __post_init__(self):
        finish(self)
        if not self.tiers:
            raise ConstraintError("KvTiers needs at least one tier")
        if any(b[0] <= a[0] for a, b in zip(self.tiers, self.tiers[1:])):
            raise ConstraintError("KvTiers: tier starts must increase")

    def tier(self, kv: float | None) -> str:
        """The tier of `kv` (an unknown voltage, None or not finite, gives the first tier here; a penalty table does
        not price such a row on it: `PenaltyTable.lookup`)."""
        if kv is None or not math.isfinite(kv):
            return self.tiers[0][1]
        name = self.tiers[0][1]
        for start, n in self.tiers:
            if kv >= start:
                name = n
        return name


@dataclass(frozen=True)
class PenaltyRule:
    """(constraint class, kV tier) → a `PenaltyClass` id; `"*"` matches any class or tier."""

    cls: str
    tier: str
    penalty: str

    def __post_init__(self):
        finish(self)


@dataclass(frozen=True)
class PenaltyTable:
    """A run's penalty table (a `Run.penalties` id names one): rules in order, first match wins, and the voltage
    tiers its rules are written in."""

    id: str
    rules: tuple[PenaltyRule, ...]
    tiers: KvTiers | None = None

    def __post_init__(self):
        finish(self)

    def lookup(self, cls: str, kv: float | None) -> str | None:
        """The penalty class id for a row of `cls` at `kv`, or None (the row stays hard). A row with no kV under a
        table with tiers is refused when the first rule its class reaches names a tier: its price would depend on the
        voltage it does not have (the cheapest tier is no answer)."""
        known = kv is not None and math.isfinite(kv)
        tier = ("*" if self.tiers is None else self.tiers.tier(kv) if known else None)
        for r in self.rules:
            if r.cls not in ("*", cls):
                continue
            if r.tier == "*" or r.tier == tier:
                return r.penalty
            if tier is None:
                raise ConstraintError(f"a {cls!r} row has no kV, and penalty table {self.id!r} prices {cls!r} rows by "
                                      f"voltage tier (rule for tier {r.tier!r}): give the row its kV")
        return None


@dataclass(frozen=True)
class Row:
    """One network or aggregate-injection row (module docstring). `nodes` and `links` map ids to coefficients (SF);
    `upper`/`lower` are the limits (None: that side is open). `cls`, `kv` and `facility` select the penalty and the
    collective grouping; `penalty` names a `PenaltyClass` directly and wins over the table; `hard=True` keeps it hard
    whatever the table says. `component` is the price component its dual enters (network rows: "congestion").
    `capacity` makes it a capacity row: {offer: coefficient} on the offer's maximum × its commitment (an offer
    with no three-part commitment counts as always on, an offer that is off or no longer in the problem as nothing).
    Such a row has no nodes or links, is `kind="aggregate"`, and its dual enters no price."""

    id: str
    nodes: Mapping[str, float]
    upper: float | None
    lower: float | None = None
    links: Mapping[str, float] = field(default_factory=FrozenMap)
    f0: float = 0.0
    kind: Literal["constraint", "aggregate"] = "constraint"
    cls: str = "base"
    kv: float | None = None
    facility: str | None = None
    penalty: str | None = None
    hard: bool = False
    component: str = "congestion"
    capacity: Mapping[str, float] = field(default_factory=FrozenMap)

    def __post_init__(self):
        finish(self)
        if self.capacity and (self.nodes or self.links or self.kind != "aggregate"):
            raise ConstraintError(f"row {self.id!r}: a capacity row is kind 'aggregate' and has no nodes or links")
        if self.upper is None and self.lower is None:
            raise ConstraintError(f"row {self.id!r}: has neither an upper nor a lower limit")
        if not math.isfinite(self.f0):
            raise ConstraintError(f"row {self.id!r}: f0 = {self.f0!r} must be a finite number")
        for what, terms in (("node", self.nodes), ("link", self.links), ("capacity", self.capacity)):
            for k, v in terms.items():
                if not (isinstance(v, (int, float)) and math.isfinite(v)):
                    raise ConstraintError(f"row {self.id!r}: {what} coefficient of {k!r} = {v!r} must be a finite number")
        for side in ("upper", "lower"):
            v = getattr(self, side)
            if v is not None and not (isinstance(v, (int, float)) and math.isfinite(v)):
                raise ConstraintError(f"row {self.id!r}: {side} = {v!r} must be a finite number")
        if self.upper is not None and self.lower is not None and self.lower > self.upper + TOL_MW:
            raise ConstraintError(f"row {self.id!r}: lower {self.lower} is above upper {self.upper}")

    @property
    def limit(self) -> float:
        """The magnitude of the row's upper limit, else its lower one. The penalty bands of each side scale with
        that side's own limit (`side_limit`)."""
        return abs(self.upper if self.upper is not None else self.lower)  # type: ignore[arg-type]

    def side_limit(self, side: Literal["upper", "lower"]) -> float | None:
        """The magnitude of one side's limit (None: that side is open): the MW a percentage band of that side is a
        share of. A two-sided row with unequal limits (MISO's RDT, 3,000 MW one way and 2,500 the other) sizes each
        side's bands on its own limit."""
        v = self.upper if side == "upper" else self.lower
        return None if v is None else abs(v)


def branch_rows(id: str, nodes: Mapping[str, float], rating: float, *, f0: float = 0.0, cls: str = "base",
                kv: float | None = None, facility: str | None = None, links: Mapping[str, float] | None = None,
                penalty: str | None = None, hard: bool = False) -> tuple[Row, Row]:
    """A monitored element in both directions: `id:+` (flow ≤ rating) and `id:-` (−flow ≤ rating), with the
    facility shared, so a collective penalty covers both."""
    fac = facility or id
    neg = {n: -v for n, v in nodes.items()}
    lneg = {n: -v for n, v in (links or {}).items()}
    common = dict(cls=cls, kv=kv, facility=fac, penalty=penalty, hard=hard)
    return (Row(f"{id}:+", dict(nodes), rating, links=dict(links or {}), f0=f0, **common),
            Row(f"{id}:-", neg, rating, links=lneg, f0=-f0, **common))


def rows_from_matrix(S, node_ids: Sequence[str], keys: Sequence[str], upper: Sequence[float], *,
                     lower: Sequence[float | None] | None = None, f0: Sequence[float] | None = None,
                     cls: Sequence[str] | str = "base", kv: Sequence[float | None] | None = None,
                     facility: Sequence[str | None] | None = None, tol: float = 0.0) -> list[Row]:
    """Rows from a dense or sparse (rows × nodes) shift-factor matrix; entries with |SF| <= tol are dropped."""
    import scipy.sparse as sp

    M = sp.csr_matrix(S)
    out = []
    for k, key in enumerate(keys):
        a, b = M.indptr[k], M.indptr[k + 1]
        coeffs = {node_ids[j]: float(v) for j, v in zip(M.indices[a:b], M.data[a:b]) if abs(v) > tol}
        out.append(Row(key, coeffs, None if upper[k] is None else float(upper[k]),
                       lower=None if lower is None or lower[k] is None else float(lower[k]),
                       f0=0.0 if f0 is None else float(f0[k]),
                       cls=cls if isinstance(cls, str) else cls[k],
                       kv=None if kv is None else kv[k], facility=None if facility is None else facility[k]))
    return out


def external_key(series: str, row: str) -> str:
    """The `SolveOptions.external` key of one row's (or one facility's) external shadow price: `<series>@<id>`."""
    return f"{series}@{row}"


def bands(pc: PenaltyClass, limit: float, external: Mapping[str, float] | None = None, *,
          rows: Sequence[str] = ()) -> list[tuple[float, float]]:
    """The slack steps of a penalty class on a row of `limit` MW: [(width MW or inf, $/MW), ...]. An external class
    prices the row at `external["<series>@<id>"]` for the first of `rows` (the row's id, then its facility) that has
    one, else at `external["<series>"]`, the class-wide value: each market-to-market constraint has its own shadow
    price in the other market. A percentage band on a 0 MW limit has no width: any overload is past every step but
    the last."""
    if pc.external is not None:
        ext = external or {}
        price = next((ext[k] for k in (*(external_key(pc.external, r) for r in rows), pc.external) if k in ext), None)
        if price is None or not math.isfinite(price):
            named = f" for {', '.join(repr(r) for r in rows)}" if rows else ""
            raise ConstraintError(f"penalty class {pc.id!r} prices rows at external series {pc.external!r}, which "
                                  f"the solve was not given{named} (SolveOptions.external: "
                                  f"{pc.external!r} or {external_key(pc.external, rows[0] if rows else '<row>')!r})")
        return [(math.inf, float(price))]
    bs = list(pc.bands)
    if not bs:
        raise ConstraintError(f"penalty class {pc.id!r} has band_keys but no bands: resolve the market on the day "
                              "first (chatlmp_markets.model.dated.resolve)")
    if bs[0][0] != 0:
        raise ConstraintError(f"penalty class {pc.id!r}: its first band starts at {bs[0][0]}, not 0; the row would "
                              f"have no price below it")
    if any(b[1] < a[1] - 1e-9 for a, b in zip(bs, bs[1:])):
        raise ConstraintError(f"penalty class {pc.id!r}: band prices decrease; an LP would fill the cheaper band first")
    scale = abs(limit) / 100.0 if pc.basis == "pct" else 1.0
    out = []
    for k, (start, price) in enumerate(bs):
        end = bs[k + 1][0] if k + 1 < len(bs) else math.inf
        out.append(((end - start) * scale if math.isfinite(end) else math.inf, float(price)))
    return [(w, p) for w, p in out if w > 0]


@dataclass(frozen=True)
class Relaxation:
    """A relaxation strategy for the pricing solve (module docstring). `classes`: the constraint classes it applies
    to (None: every soft row). `over`: the over-relaxation share (`over_relax`), of the solved flow
    (`over_of="flow"`, the default) or of the violation (`"violation"`: MISO relaxes a limit by its violation and a
    further margin of about 1%, BPM-002 Att. B §6.3). `delta`: the MW range a relaxed slack keeps beyond the scheduling
    run's value (`bounded_slack`; a relaxed row whose range binds is still priced at the parameter). `also`
    (`bounded_slack` only): `"balance"` treats the areas' shortage and surplus columns, `"requirement"` the reserve
    requirements' violation steps, the same way (CAISO's energy balance and AS minimum relaxations)."""

    strategy: Literal["raise_to_flow", "over_relax", "bounded_slack"]
    classes: frozenset[str] | None = None
    over: float = 0.01
    delta: float = 1.0
    also: frozenset[str] = frozenset()
    over_of: Literal["flow", "violation"] = "flow"

    def __post_init__(self):
        if self.classes is not None:
            object.__setattr__(self, "classes", frozenset(self.classes))
        object.__setattr__(self, "also", frozenset(self.also))
        finish(self)
        if self.over < 0 or self.delta < 0:
            raise ConstraintError("Relaxation: over and delta must be >= 0")
        if self.also - {"balance", "requirement"}:
            raise ConstraintError(f"Relaxation.also: {sorted(self.also)} (balance, requirement)")
        if self.also and self.strategy != "bounded_slack":
            raise ConstraintError("Relaxation.also: only bounded_slack bounds the balance and requirements")
        if self.over_of not in ("flow", "violation"):
            raise ConstraintError(f"Relaxation.over_of: {self.over_of!r} (flow, violation)")

    def applies(self, row: Row) -> bool:
        return self.classes is None or row.cls in self.classes


KV_TIERS_ERCOT = KvTiers(((0.0, "generic"), (2.0, "69 kV"), (100.0, "115-138 kV"), (200.0, "345 kV")))
"""The tiers of the core's `engine/scopf.kv_band` (tested equal), for tables written in ERCOT's bands."""

__all__ = ["ConstraintError", "KV_TIERS_ERCOT", "KvTiers", "PenaltyRule", "PenaltyTable", "Relaxation", "Row",
           "bands", "branch_rows", "rows_from_matrix"]
