"""The fundamental supply stack: a reference-price model for markets whose offers are
never public, IESO first.

There is nothing to replay in such a market, so this is a model, not a re-clear: the stack is built from public
inputs, and a price it produces is **inferred**, whatever its inputs are.

| Supply | Price | MW |
|---|---|---|
| `ThermalTranche` | heat rate × public fuel price + variable O&M | capacity × availability |
| `PublishedOutput` | fixed (no price: a price-taking block) or an assumed price (hydro's opportunity cost) | published output |
| `IntertieModel` | the neighbour's price + hurdle + slope × MW, as an import offer and an export bid | modelled limits |

**Provenance.** Every number is a `Sourced`: its `value`, its `basis` (`"published"` or `"inferred"`) and its `source`.
- `Sourced(v)` is inferred: an input nobody labelled is never taken as published. A published value must name its source.
- A `StackPiece` lists its inputs by name. Its `basis` is inferred when any input is, and always for an intertie: a
  neighbour's price may be published, the supply response to it is modelled.
- A `FundamentalResult` gives every input under `provenance`, the inferred ones under `inferred`, and `basis` is always
  `"inferred"`. Scores of these prices against published ones are measures of a model and belong with that label.

A sloped piece (an intertie with a slope) is cut by the LP's `curves.Cutter`, so a price set on one is good to the
cutter's step ($0.01 by default). Block pieces price exactly.

    fuels = {"gas": published(3.1, "EIA Henry Hub")}
    stack = build_stack([ThermalTranche("cc", "gas", published(3000, "fleet list"), inferred(7.0), inferred(3.0))],
                        [PublishedOutput("nuclear", "nuclear", published(5000, "generator output"))],
                        [IntertieModel("ny", published(32.0, "NYISO DAM"), inferred(2.0), published(1000, "tie limits"),
                                       published(800, "tie limits"), inferred(0.01))], fuels)
    res = stack.clear(published(13000, "market demand"))
    res.price, res.marginal, res.basis, res.inferred

Market values (heat rates, hurdles, price limits, which public series feed which input) are the market package's and
come in as arguments. A market's `HourModel` calls this per hour, and `FundamentalResult.row()` is the flat row it
stores.
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Literal

from ..clearing.curves import Curve
from ..clearing.problem import AreaSpec, Bid, Node, Offer, Problem, SolveOptions
from ..model._frozen import FrozenMap, ModelError, finish

Basis = Literal["published", "inferred"]
SYSTEM = "system"
TOL = 1e-6


class FundamentalError(ModelError):
    """A stack that cannot be built or cleared: a missing fuel price, a value out of range, an unlabelled source."""


@dataclass(frozen=True)
class Sourced:
    """A number and where it came from (module docstring). `inferred` by default; `published` must name its `source`."""

    value: float
    basis: Basis = "inferred"
    source: str | None = None

    def __post_init__(self):
        finish(self)
        if not (isinstance(self.value, (int, float)) and math.isfinite(self.value)):
            raise FundamentalError(f"Sourced value {self.value!r}: must be a finite number")
        if self.basis == "published" and not self.source:
            raise FundamentalError(f"a published value ({self.value:g}) must name its source")

    @property
    def inferred(self) -> bool:
        return self.basis == "inferred"

    def as_dict(self) -> dict:
        return {"value": self.value, "basis": self.basis, "source": self.source}


def published(value: float, source: str) -> Sourced:
    return Sourced(value, "published", source)


def inferred(value: float, source: str | None = None) -> Sourced:
    return Sourced(value, "inferred", source)


@dataclass(frozen=True)
class ThermalTranche:
    """A block of thermal capacity, one heat rate (MMBtu/MWh) on one fuel. `vom` is $/MWh; `availability` a fraction."""

    id: str
    fuel: str
    capacity: Sourced
    heat_rate: Sourced
    vom: Sourced = field(default_factory=lambda: Sourced(0.0))
    availability: Sourced = field(default_factory=lambda: Sourced(1.0))

    def __post_init__(self):
        finish(self)
        if self.capacity.value < 0 or self.heat_rate.value < 0:
            raise FundamentalError(f"tranche {self.id!r}: capacity and heat rate must be >= 0")
        if not 0 <= self.availability.value <= 1:
            raise FundamentalError(f"tranche {self.id!r}: availability {self.availability.value:g} must be in [0, 1]")


@dataclass(frozen=True)
class PublishedOutput:
    """Output of a resource class that is published rather than offered (nuclear, hydro, wind): `output` MW, taken as a
    fixed block (`price` None, which can never set the price) or offered at `price` $/MWh."""

    id: str
    kind: str
    output: Sourced
    price: Sourced | None = None

    def __post_init__(self):
        finish(self)
        if self.output.value < 0:
            raise FundamentalError(f"output {self.id!r}: MW must be >= 0")


@dataclass(frozen=True)
class IntertieModel:
    """Intertie supply modelled from a neighbour's price: imports offered at neighbour + hurdle + slope·MW, exports bid at
    neighbour − hurdle − slope·MW, within the limits (MW magnitudes)."""

    id: str
    neighbour_price: Sourced
    hurdle: Sourced
    import_limit: Sourced
    export_limit: Sourced
    slope: Sourced = field(default_factory=lambda: Sourced(0.0))

    def __post_init__(self):
        finish(self)
        if self.import_limit.value < 0 or self.export_limit.value < 0 or self.slope.value < 0:
            raise FundamentalError(f"intertie {self.id!r}: limits and slope must be >= 0")


@dataclass(frozen=True)
class StackPiece:
    """One piece of the stack: `mw` from `price` $/MWh, rising (a demand piece: falling) by `slope` per MW. `kind` is the
    resource class, `side` supply or demand, `inputs` the numbers it was built from by name."""

    id: str
    kind: str
    side: Literal["supply", "demand"]
    mw: float
    price: float
    slope: float
    inputs: Mapping[str, Sourced] = field(default_factory=FrozenMap)
    modelled: bool = False

    def __post_init__(self):
        finish(self)

    @property
    def basis(self) -> Basis:
        return "inferred" if self.modelled or any(v.inferred for v in self.inputs.values()) else "published"

    def price_at(self, mw: float) -> float:
        return self.price + (1.0 if self.side == "supply" else -1.0) * self.slope * mw


@dataclass(frozen=True)
class FundamentalResult:
    """One cleared interval (module docstring). `marginal` is the piece setting the price, or None; `provenance` is
    {"<piece>.<input>": Sourced} for every input, `inferred` the sorted keys of those inferred."""

    status: str
    price: float
    marginal: str | None
    dispatch: Mapping[str, float]
    provenance: Mapping[str, Sourced]
    inferred: tuple[str, ...]
    basis: Literal["inferred"] = "inferred"

    def __post_init__(self):
        finish(self)

    @property
    def ok(self) -> bool:
        return self.status == "Optimal"

    def row(self) -> dict:
        """The flat row an `HourModel` stores for this interval."""
        return {"status": self.status, "price": self.price, "marginal": self.marginal, "basis": self.basis,
                "n_inferred": len(self.inferred), "n_inputs": len(self.provenance)}


@dataclass(frozen=True)
class FundamentalStack:
    """The stack of one interval: `pieces` (supply by rising price, then demand by falling price) and `fixed`, the
    price-taking published output."""

    pieces: tuple[StackPiece, ...]
    fixed: tuple[StackPiece, ...] = ()

    def __post_init__(self):
        finish(self)

    def supply_curve(self) -> list[tuple[float, float, str]]:
        """(cumulative MW, price at the piece's end, piece id) of the supply pieces in merit order, after the fixed MW."""
        q = sum(p.mw for p in self.fixed)
        out = []
        for p in self.pieces:
            if p.side == "supply" and p.mw > TOL:
                q += p.mw
                out.append((q, p.price_at(p.mw), p.id))
        return out

    def problem(self, demand: float, *, price_floor: float | None = None, price_cap: float | None = None) -> Problem:
        """The copper-plate `Problem` of this stack at `demand` MW."""
        p = Problem()
        p.add_area(AreaSpec(SYSTEM, price_cap=price_cap, price_floor=price_floor))
        p.add_node(Node(SYSTEM, SYSTEM, load=float(demand)))
        for f in self.fixed:
            if f.mw > 0:
                p.add_fixed(f.id, SYSTEM, f.mw)
        for s in self.pieces:
            if s.mw <= TOL:
                continue
            if s.side == "supply":
                c = Curve.blocks([(s.mw, s.price)]) if s.slope == 0 else \
                    Curve(((0.0, s.price), (s.mw, s.price_at(s.mw))), "slope")
                p.add_offer(Offer(s.id, SYSTEM, c))
            else:
                c = Curve.blocks([(s.mw, s.price)], "bid") if s.slope == 0 else \
                    Curve(((0.0, s.price), (s.mw, s.price_at(s.mw))), "slope", "bid")
                p.add_bid(Bid(s.id, SYSTEM, c))
        return p

    def clear(self, demand: Sourced, *, price_floor: float | None = None, price_cap: float | None = None,
              options: SolveOptions | None = None) -> FundamentalResult:
        """Clear the stack at `demand` MW. Without a price floor, more fixed output than demand has no solution."""
        opts = options or SolveOptions()
        sol = self.problem(demand.value, price_floor=price_floor, price_cap=price_cap).solve(opts)
        prov: dict[str, Sourced] = {"demand.mw": demand}
        for s in (*self.fixed, *self.pieces):
            for name, v in s.inputs.items():
                prov[f"{s.id}.{name}"] = v
        inf = tuple(sorted(k for k, v in prov.items() if v.inferred))
        if not sol.ok:
            return FundamentalResult(sol.status, math.nan, None, {}, prov, inf)
        price = float(sol.lam[SYSTEM])
        got = {**sol.dispatch, **sol.bids}
        got.update({f.id: f.mw for f in self.fixed})
        marginal = None
        near = max(1e-3, opts.cutter.step)  # a sloped piece is priced at the midpoint of its LP cut
        for s in self.pieces:
            mw = got.get(s.id, 0.0)
            if TOL < mw < s.mw - TOL and abs(s.price_at(mw) - price) <= near:
                marginal = s.id
                break
        return FundamentalResult(sol.status, price, marginal, got, prov, inf)


def build_stack(thermal: Iterable[ThermalTranche], outputs: Iterable[PublishedOutput], ties: Iterable[IntertieModel],
                fuels: Mapping[str, Sourced]) -> FundamentalStack:
    """The interval's stack from its inputs. A tranche whose fuel has no price is refused: a stack missing one fuel would
    look complete."""
    supply: list[StackPiece] = []
    demand: list[StackPiece] = []
    fixed: list[StackPiece] = []
    for t in thermal:
        fuel = fuels.get(t.fuel)
        if fuel is None:
            raise FundamentalError(f"tranche {t.id!r}: no price for fuel {t.fuel!r} (have: {', '.join(sorted(fuels))})")
        supply.append(StackPiece(t.id, "thermal", "supply", t.capacity.value * t.availability.value,
                                 t.heat_rate.value * fuel.value + t.vom.value, 0.0,
                                 {"capacity": t.capacity, "availability": t.availability, "heat_rate": t.heat_rate,
                                  "fuel_price": fuel, "vom": t.vom}))
    for o in outputs:
        if o.price is None:
            fixed.append(StackPiece(o.id, o.kind, "supply", o.output.value, math.nan, 0.0, {"output": o.output}))
        else:
            supply.append(StackPiece(o.id, o.kind, "supply", o.output.value, o.price.value, 0.0,
                                     {"output": o.output, "price": o.price}))
    for tie in ties:
        common = {"neighbour_price": tie.neighbour_price, "hurdle": tie.hurdle, "slope": tie.slope}
        supply.append(StackPiece(f"{tie.id}:import", "intertie", "supply", tie.import_limit.value,
                                 tie.neighbour_price.value + tie.hurdle.value, tie.slope.value,
                                 {**common, "limit": tie.import_limit}, modelled=True))
        demand.append(StackPiece(f"{tie.id}:export", "intertie", "demand", tie.export_limit.value,
                                 tie.neighbour_price.value - tie.hurdle.value, tie.slope.value,
                                 {**common, "limit": tie.export_limit}, modelled=True))
    supply.sort(key=lambda s: (s.price, s.id))
    demand.sort(key=lambda s: (-s.price, s.id))
    return FundamentalStack(tuple(supply + demand), tuple(fixed))


__all__ = ["Basis", "FundamentalError", "FundamentalResult", "FundamentalStack", "IntertieModel", "PublishedOutput",
           "Sourced", "StackPiece", "ThermalTranche", "build_stack", "inferred", "published"]
