"""Rung E2 for IESO: the fundamental reference-price mode (feature F13), an `HourModel` for the shared harness.

IESO never publishes offers or bids, so there is nothing to re-clear, and no masked-supply stack to feed commitment
inference: that path applies to masked markets only, and no masked offer is ever attributed to a unit or location in
any market. E2 is therefore a **model** of the reference price, built on `chatlmp_markets.backcast.fundamental`:

| Supply | From | Basis |
|---|---|---|
| Gas tranches | heat rate x fuel price + VOM, over a share of the hour's available gas capacity | heat rate, VOM, share: inferred. Capacity: realised (GenOutputCapability). Fuel price: as its row says |
| Nuclear, hydro, wind, solar, biofuel | the hour's realised output, fixed (or at an assumed price, `output_prices.csv`) | output: realised (GenOutputCapability); any price: inferred |
| Imports | import offers around the neighbour's price | always inferred: the response is modelled, whatever the price's basis |

**Demand** is the day-ahead totals' `Total Energy` less the day-ahead virtual supply scheduled over all hubs
(`DAVirtualTransactions`, `Total Supply Scheduled`). IESO defines Total Energy as scheduled supply: internal generation
plus virtual supply plus imports (Day-Ahead Totals Report Help File, Public, March 2024, p.2; Total Load is Total Energy
less Total Loss), so it already balances Ontario load, losses, exports and virtual demand. What internal generation and
imports must supply together is therefore Total Energy less virtual supply, and exports are not modelled again (the
`export_limit` of `ties.csv` is read and not used).

**The supply basis is realised, not day-ahead.** `GenOutputCapability` is real-time output and availability, created
during the delivery day, while the price scored is the day-ahead reference price set the day before. A wind hour that
came in 500 MW off its day-ahead schedule moves the model's error with the input still read from a public file, so every
GenOutputCapability input is labelled `realised` in its source, and the guide and the op's notes say so. IESO publishes
no day-ahead schedule per fuel in the reports read here.

Prices are held to IESO's bounds (`caps.settlement_floor` and `caps.mmcp`). The result is compared with the published
reference price at Richview, by hour class. **Offers are never public, so this is never a re-clear**: its price is always
inferred, every model input is labelled, and its C$5 to C$15 median target (a chosen target, not a measured figure) is
report-only until measured on real days (`ladder.REPORT_ONLY`). Publishing a number from it as IESO's would misstate it. Each row says whether the
model priced the hour at the cap (`at_cap:ONT`: short of supply), since such an hour's error measures the shortage.

**Missing inputs.** A missing value is never read as 0 MW. What must be filed is `backcast.inputs`' folder; a day without
a file, without a reference price or totals for every hour, or whose `ties.csv` zone matches no zone of the day's
published intertie limits says why (`FundamentalModel.why`) and is not scored. Within a day, an hour in which a listed
generator of a fuel the stack places has no value (a blank `EnergyMW`, or no entry for the hour while the file has it),
a fuel the stack places with no generator listed, or no virtual-supply total, is not modelled: its row has
`solve_status` `missing_input` (`chatlmp_markets.backcast.MISSING_INPUT`) and a `missing` column naming each gap, so
`markets.backcast` says so and leaves it out of the scores.

**The stamp** (`engine_sources`, `inputs_key`): every module this model reaches by import inside this package and
`chatlmp_markets`, and this package's parameter tables, so a code or table correction re-clears the stored hours; and
the content of every file a day reads (the assumptions folder and each report's in-force file), so a re-issued file
re-clears that day.

`published_aggregates` is the hour's published totals, one row per hour with the hour's class; `run` scores the model
against the published reference price, not against these.
"""
from __future__ import annotations

import math
from datetime import date, datetime
from pathlib import Path
from typing import Any

import pandas as pd
from chatlmp.agent.errors import AgentError
from chatlmp_markets.backcast import MISSING_INPUT, HourClassifier, check_aggregates
from chatlmp_markets.backcast import fundamental as F
from chatlmp_markets.backcast.fundamental import IntertieModel, PublishedOutput, ThermalTranche, build_stack, published
from chatlmp_markets.backcast.stamps import content_hash, module_sources, package_data
from chatlmp_markets.data import unread

from ..data.files import hour_end
from . import inputs as I

ONT = "ONT"
MEASURES = {"generation": "Total Energy", "demand": "Total Load"}  # market-quantity names of DATotals' Energies
FIXED_FUELS = ("NUCLEAR", "HYDRO", "WIND", "SOLAR", "BIOFUEL")  # realised output, taken as it was
HOURS = tuple(range(1, 25))
VARIANT = "fundamental"
SCORED = {"lambda:ONT": ("price", "published_pref")}
AT_CAP = f"at_cap:{ONT}"
VIRTUAL_SUPPLY = "Total Supply Scheduled"  # DAVirtualTransactions' all-hub line of scheduled virtual supply
REALISED = "IESO GenOutputCapability, realised real-time"  # the basis of every GenOutputCapability input
ALWAYS_INFERRED = ("the reference price itself: a supply-stack model, never a re-clear, because offers and bids are "
                   "never published",
                   "intertie supply: modelled from the neighbours' prices, always inferred",
                   "fixed output and gas capacity: realised real-time values (GenOutputCapability, created during the "
                   "delivery day), scored against the day-ahead reference price set the day before")
UNBOUNDED = 9999.0
DAY_REPORTS = ("DAHourlyEnergyLMP", "DAConstrShadowPrices", "DATotals", "DAVirtualTransactions", "GenOutputCapability",
               "DAIntertieSchedLimits2")  # every report a day's hours read (`inputs_key`)


class RungRefused(RuntimeError):
    """The rung cannot run for the reason in the message."""


def published_aggregates(data, day: date, classifier: HourClassifier | None = None) -> pd.DataFrame | None:
    """The day's published aggregates in the shared table's shape (`check_aggregates`: `hour`, `area`, `generation`,
    `demand`), plus `hour_class`. None when DATotals has no file for the day."""
    records = data.totals(day)
    if records is None:
        return None
    rows: dict[int, dict] = {}
    for rec in records:
        if rec.quantity not in MEASURES.values():
            continue
        he = data.hour_ending(rec.interval_end)
        row = rows.setdefault(he, {"hour": he, "area": ONT, "interval_end": rec.interval_end})
        for measure, quantity in MEASURES.items():
            if rec.quantity == quantity:
                row[measure] = rec.mw
    table = pd.DataFrame([rows[h] for h in sorted(rows)])
    check_aggregates(table.drop(columns=["interval_end"]), (ONT,), tuple(table["hour"]), ())
    clf = classifier or HourClassifier(base="EST")
    table["hour_class"] = [clf.classify(_ts(t)) for t in table["interval_end"]]
    return table.drop(columns=["interval_end"])


def _ts(t) -> datetime:
    return t.to_pydatetime() if hasattr(t, "to_pydatetime") else t


def _needs(what: str) -> AgentError:
    return AgentError("unavailable", what, f"file what is missing, as `{I.ENV}` documents (python -m chatlmp_ieso.guide)")


class FundamentalModel:
    """The E2 `HourModel`: see the module docstring. Built by `IesoData.hour_model`, with the folder already read."""

    market = "ieso"
    variants: dict[str, Any] = {VARIANT: {"mode": "fundamental reference price (F13)",
                                          "demand": "DATotals Total Energy less DAVirtualTransactions virtual supply",
                                          "ties": "imports only (exports are inside Total Energy)"}}
    default_variant = VARIANT

    def __init__(self, data, assumptions: I.Assumptions, folder: Path):
        self.data = data
        self.assumptions = assumptions
        self.folder = folder
        self._cache: dict[date, dict | str] = {}

    # ---- HourModel ----------------------------------------------------------------------------------------------
    @property
    def inferred_inputs(self) -> list[str]:
        return [*ALWAYS_INFERRED, *self.assumptions.inferred_names()]

    def engine_sources(self) -> dict[str, str | Path]:
        """Every file a stored hour depends on (module docstring, "The stamp"): the modules this model, its data reader
        and the shared fundamental mode reach by import inside this package and `chatlmp_markets`, and this package's
        parameter tables."""
        mods = (__name__, I.__name__, F.__name__, type(self.data).__module__)
        files: dict[str, str | Path] = dict(module_sources(*mods, within={"chatlmp_markets", "chatlmp_ieso"}))
        files |= package_data("chatlmp_ieso")
        params = self.data.params_dir()
        if params is not None:
            seen = {Path(p).resolve() for p in files.values()}
            files |= {f"ieso:params/{p.name}": p for p in sorted(Path(params).glob("*.csv"))
                      if p.is_file() and p.resolve() not in seen}
        return files

    def days(self) -> list[date]:
        return list(self.data.price_days())

    def hours(self, day: date) -> tuple[int, ...]:
        return HOURS

    def inputs_key(self, variant: str, day: date) -> dict | None:
        if isinstance(self._inputs(day), str):
            return None
        # by content: the assumptions and each report's in-force file of the day, so a re-issued file re-clears; and
        # every report of the day (`IesoData.vintage`), which prices and constraints both name
        return {"assumptions": {p.name: content_hash(p) for p in I.files(self.folder)},
                "reports": {r: (p.name, content_hash(p)) for r, p in self.data.day_files(day, DAY_REPORTS).items()},
                "prices": self.data.vintage("prices", day), "constraints": self.data.vintage("constraints", day)}

    def run_hours(self, variant: str, day: date, hours) -> list[dict]:
        inputs = self._inputs(day)
        if isinstance(inputs, str):  # the harness only asks for a day with inputs
            raise _needs(f"IESO E2 has no inputs for {day}: {inputs}")
        return [self._row(inputs, he) for he in hours]

    def why(self, day: date) -> str | None:
        """Why a day cannot be scored, or None when it has every input."""
        inputs = self._inputs(day)
        return inputs if isinstance(inputs, str) else None

    # ---- inputs ----------------------------------------------------------------------------------------------------
    def _inputs(self, day: date) -> dict | str:
        if day not in self._cache:
            try:
                self._cache[day] = self._read(day)
            except AgentError as e:
                self._cache[day] = e.message
            except (ValueError, KeyError) as e:  # a file whose shape the shared checks refuse: the day's reason
                self._cache[day] = f"its published totals could not be read for {day}: {e}"
        return self._cache[day]

    def _virtual_supply(self, day: date) -> tuple[dict[int, float], str | None]:
        """{hour-ending: virtual supply scheduled over all hubs}, and why an hour has none (None when the file is there)."""
        records = self.data.virtual_totals(day)
        if records is None:
            return {}, f"virtual supply: no DAVirtualTransactions file for {day}"
        return {self.data.hour_ending(r.interval_end): float(r.mw) for r in records
                if r.zone is None and r.kind == VIRTUAL_SUPPLY}, None

    def _read(self, day: date) -> dict | str:
        """Everything the day's 24 hours read, or the reason it cannot be scored."""
        from ..data import market_data as MD
        from ..rules.caps import bounds

        a, data = self.assumptions, self.data
        frame = unread(data.prices(day, "da_lmp"))[0]
        if frame is None or "Reference Price" not in frame:
            return f"no day-ahead reference price for {day}"
        pref = {data.hour_ending(t): float(v) for t, v in frame.groupby("interval_end")["Reference Price"].first().items()}
        table = published_aggregates(data, day)
        if table is None:
            return f"no DATotals file for {day}"
        energy = {int(h): float(v) for h, v in zip(table["hour"], table["generation"]) if pd.notna(v)}
        gens = data.generator_output(day)
        if gens is None:
            return f"no GenOutputCapability file for {day}"
        thermal = {t.fuel for t in a.tranches}
        placed = thermal | set(FIXED_FUELS)
        output: dict[tuple[int, str], float] = {}
        avail: dict[tuple[int, str], float] = {}
        gaps: dict[int, list[str]] = {}
        fuels_seen: set[str] = set()
        hours_seen: set[int] = set()
        by_unit: dict[tuple[str, str], dict[int, Any]] = {}
        for r in gens.records:
            he = data.hour_ending(r.interval_end)
            hours_seen.add(he)
            fuels_seen.add(r.fuel)
            by_unit.setdefault((r.generator, r.fuel), {})[he] = r
        unknown = sorted(fuels_seen - placed)
        if unknown:
            return f"GenOutputCapability lists fuel(s) {', '.join(unknown)} that the stack does not place"
        for (unit, fuel), per in by_unit.items():
            for he in HOURS:
                r = per.get(he)
                value = None if r is None else (r.available_mw if fuel in thermal else r.output_mw)
                if value is None:  # blank, or no entry for the hour: never 0 MW
                    what = "capacity" if fuel in thermal else "output"
                    gaps.setdefault(he, []).append(f"{what}:{unit}" + ("" if r is not None else " (no entry for the hour)"))
                elif fuel in thermal:
                    avail[he, fuel] = avail.get((he, fuel), 0.0) + value
                else:
                    output[he, fuel] = output.get((he, fuel), 0.0) + value
        for fuel in sorted(placed - fuels_seen):  # a fuel the stack places, with no generator in the file
            for he in HOURS:
                gaps.setdefault(he, []).append(f"output:{fuel} (no generator of this fuel is listed)")
        limits = data.intertie_limits(day)
        if limits is None:
            return f"no DAIntertieSchedLimits2 file for {day}"
        lim = {(r.zone, data.hour_ending(r.interval_end)): r for r in limits}
        zones = {z for z, _h in lim}
        for tie in a.ties:
            if f"{tie.zone}N" not in zones or f"{tie.zone}X" not in zones:
                return (f"{I.TIES} zone {tie.zone!r} matches no zone of the day's DAIntertieSchedLimits2 (it lists "
                        f"{', '.join(sorted(zones))}): a mistyped zone would price its tie on the assumed limits")
        vs, no_vs = self._virtual_supply(day)
        for he in HOURS:
            if no_vs:
                gaps.setdefault(he, []).append(no_vs)
            elif he not in vs:
                gaps.setdefault(he, []).append(f"virtual supply: no all-hub {VIRTUAL_SUPPLY!r} for hour {he}")
        cons = None
        try:
            cons = data.constraints(day)
        except AgentError:
            pass  # hour classes only; the price does not read them
        binding = None if cons is None else {data.hour_ending(k): int(n) for k, n in cons.groupby("interval_end").size().items()}
        fuel_prices = {t.fuel: a.fuels.get((day, t.fuel)) for t in a.tranches}
        for name, have in (("hours of GenOutputCapability", hours_seen), ("hours of the reference price", set(pref)),
                           ("hours of DATotals", set(energy))):
            if set(HOURS) - have:
                return f"{name} missing for {day}: {sorted(set(HOURS) - have)}"
        missing = sorted(f for f, p in fuel_prices.items() if p is None)
        if missing:
            return f"{I.FUEL} has no row for {day} for {', '.join(missing)}"
        for tie in a.ties:
            gaps_ = [h for h in HOURS if (day, h, tie.neighbour) not in a.neighbours]
            if gaps_:
                return f"{I.NEIGHBOUR} has no price of {tie.neighbour} for {day}, hours {gaps_}"
        b = bounds(MD.market_table(), day)
        return {"day": day, "pref": pref, "energy": energy, "virtual": vs, "output": output, "avail": avail, "lim": lim,
                "binding": binding, "gaps": gaps, "fuels": fuel_prices, "floor": b.floor, "cap": b.cap,
                "clf": MD.e2_classifier(day)}

    def _limit(self, inputs: dict, zone: str, suffix: str, he: int, assumed: float, source: str):
        rec = inputs["lim"].get((f"{zone}{suffix}", he))
        if rec is None or abs(rec.mw) >= UNBOUNDED:
            return F.inferred(assumed, source)
        return published(abs(rec.mw), "IESO DAIntertieSchedLimits2")

    def _stack(self, inputs: dict, he: int) -> F.FundamentalStack:
        a, thermal = self.assumptions, []
        for t in a.tranches:
            mw = inputs["avail"].get((he, t.fuel), 0.0)  # every listed unit has a value here, or the hour is not modelled
            thermal.append(ThermalTranche(t.id, t.fuel, published(mw, f"{REALISED} AvailCapacity"),
                                          F.inferred(t.heat_rate, t.source), F.inferred(t.vom, t.source),
                                          F.inferred(t.share, t.source)))
        outputs = []
        for kind in FIXED_FUELS:
            mw = inputs["output"].get((he, kind), 0.0)
            outputs.append(PublishedOutput(kind.lower(), kind.lower(), published(mw, f"{REALISED} Output"),
                                           a.output_prices.get(kind)))
        ties = []
        for tie in a.ties:
            ties.append(IntertieModel(tie.zone, a.neighbours[inputs["day"], he, tie.neighbour], F.inferred(tie.hurdle, tie.source),
                                      self._limit(inputs, tie.zone, "N", he, tie.import_limit, tie.source),
                                      F.inferred(0.0, "exports are inside DATotals Total Energy: not modelled"),
                                      F.inferred(tie.slope, tie.source)))
        stack = build_stack(thermal, outputs, ties, inputs["fuels"])
        return F.FundamentalStack(tuple(p for p in stack.pieces if p.side == "supply"), stack.fixed)

    def _row(self, inputs: dict, he: int) -> dict:
        ref = inputs["pref"][he]
        binding = inputs["binding"]
        end = hour_end(inputs["day"], he)
        n = 1 if binding is None else binding.get(he, 0)  # no list yet is not "uncongested"
        common = {"hour": he, "published_pref": ref,
                  "hour_class": inputs["clf"].classify(_ts(end), binding=n, energy=ref)}
        gaps = inputs["gaps"].get(he)
        if gaps:
            return {**common, "price": math.nan, "solve_status": MISSING_INPUT, "missing": "; ".join(dict.fromkeys(gaps)),
                    "marginal": None, "basis": "inferred", "n_inferred": 0, "n_inputs": 0, "inferred_keys": "",
                    AT_CAP: False}
        demand = float(inputs["energy"][he]) - inputs["virtual"][he]
        res = self._stack(inputs, he).clear(
            published(demand, "IESO DATotals Total Energy less DAVirtualTransactions Total Supply Scheduled"),
            price_floor=inputs["floor"], price_cap=inputs["cap"])
        row = res.row()
        at_cap = bool(res.ok and row["price"] >= inputs["cap"] - 1e-9)
        return {**common, "price": row["price"], "solve_status": row["status"], "missing": "", "marginal": row["marginal"],
                "basis": row["basis"], "n_inferred": row["n_inferred"], "n_inputs": row["n_inputs"],
                "inferred_keys": "|".join(res.inferred), AT_CAP: at_cap}
