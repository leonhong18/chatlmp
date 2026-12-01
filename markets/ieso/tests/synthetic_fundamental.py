"""A synthetic world for rung E2: a literal supply stack with a known answer, in IESO's file formats plus the fundamental
mode's input files. Everything here is invented; nothing comes from a real file.

The published reference price is the literal stack's own clearing price, found here by a bisection that does not use
`chatlmp_markets.backcast.fundamental` (`solve`), so the model is scored against an answer it did not compute.

The world follows IESO's own definition of the day-ahead totals (Day-Ahead Totals Report Help File, Public, March 2024,
p.2): `Total Energy` is scheduled supply, internal generation plus virtual supply plus imports, so it already balances
load, losses, exports and virtual demand. What internal generation and imports supply together is Total Energy less the
virtual supply scheduled (`VIRTUAL`, written in DAVirtualTransactions), and exports are not a separate demand.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import synthetic as S
import synthetic_backcast as W

DAYS = (date(2026, 11, 6), date(2026, 11, 7), date(2026, 11, 8))
GAS = {DAYS[0]: 4.00, DAYS[1]: 4.50, DAYS[2]: 3.50}          # $/MMBtu
NEIGHBOUR = {DAYS[0]: 45.0, DAYS[1]: 38.0, DAYS[2]: 52.0}    # $/MWh, the day's price next door
WIND_UP = {DAYS[0]: 0.0, DAYS[1]: 300.0, DAYS[2]: -200.0}    # MW, on top of FIXED["WIND"]

TRANCHES = (("CC1", "GAS", 0.5, 7.0, 3.0), ("CC2", "GAS", 0.3, 8.0, 4.0), ("PK", "GAS", 0.2, 11.0, 6.0))
GAS_UNITS = (("GASA-G1", 3500.0), ("GASB-G1", 2500.0))
FIXED = {"NUCLEAR": 8000.0, "HYDRO": 3000.0, "WIND": 1000.0, "SOLAR": 200.0, "BIOFUEL": 50.0}
TIE = ("NYSI", "NYISO", 3.0, 0.01, 1000.0)     # zone, neighbour, hurdle, slope, limit
UNBOUNDED_HOUR = 5
FLOOR, CAP = -100.0, 2000.0

# Total Energy by hour-ending: chosen so that each piece of the stack sets a price on some hour.
ENERGY = {1: 11500.0, 2: 12000.0, 3: 12000.0, 4: 11500.0, 5: 10900.0,
          6: 14000.0, 7: 15500.0, 8: 15500.0, 9: 15500.0, 10: 15500.0, 11: 16500.0, 12: 16500.0,
          13: 17000.0, 14: 17000.0, 15: 17000.0, 16: 17000.0, 17: 17000.0, 18: 17300.0,
          19: 18000.0, 20: 18000.0, 21: 19500.0, 22: 14000.0, 23: 14000.0, 24: 14000.0}
VIRTUAL = {he: 150.0 for he in range(1, 25)}  # MW of virtual supply scheduled over all hubs, inside Total Energy


def tranche_prices(gas: float, heat_rates: dict[str, float] | None = None) -> dict[str, float]:
    return {tid: (heat_rates or {}).get(tid, hr) * gas + vom for tid, _f, _s, hr, vom in TRANCHES}


def need(he: int) -> float:
    """What internal generation and imports supply together: Total Energy less virtual supply (module docstring)."""
    return ENERGY[he] - VIRTUAL[he]


def _excess(p: float, day: date, he: int, heat_rates: dict[str, float] | None) -> float:
    """Supply at price p (fixed output, gas, imports) minus the need (rising in p). A block is in at its own price."""
    gas, n = GAS[day], NEIGHBOUR[day]
    _zone, _nbr, hurdle, slope, limit = TIE
    supply = sum(FIXED.values()) + WIND_UP[day]
    prices = tranche_prices(gas, heat_rates)
    supply += sum(sum(mw for _u, mw in GAS_UNITS) * share for tid, _f, share, _h, _v in TRANCHES if p >= prices[tid])
    supply += max(0.0, min((p - (n + hurdle)) / slope, limit))
    return supply - need(he)


def _lowest(day: date, he: int, heat_rates: dict[str, float] | None, more: bool) -> float:
    """The lowest price in [FLOOR, CAP] at which supply meets the need (`more`: exceeds it), by bisection; a block's own
    price is found exactly."""
    meets = (lambda x: x > 1e-9) if more else (lambda x: x >= 0)
    if meets(_excess(FLOOR, day, he, heat_rates)):
        return FLOOR
    if not meets(_excess(CAP, day, he, heat_rates)):
        return CAP
    lo, hi = FLOOR, CAP
    for _ in range(200):
        mid = (lo + hi) / 2
        if meets(_excess(mid, day, he, heat_rates)):
            hi = mid
        else:
            lo = mid
    for price in tranche_prices(GAS[day], heat_rates).values():  # a block's price, not a bisection's neighbour of it
        if abs(hi - price) < 1e-6:
            return price
    return hi


def solve(day: date, he: int, heat_rates: dict[str, float] | None = None) -> float:
    """The stack's price: the lowest price in [FLOOR, CAP] at which supply meets demand and exports, by bisection (a price
    at the bound means the stack is short or long).

    An exact tie, a need that some block fills exactly so that nothing on the margin can move both ways, is priced at the
    incremental price, the cost of one more MW: the next block up, or the tie's price where it starts there. That is the
    shared clearing core's rule (chatlmp-markets `clearing/problem.py`, "Solving" step 4), so the oracle
    states it too. On 2026-11-08 hours 13 to 17 the need, 17,000 - 150 = 16,850 MW, is exactly 12,050 MW fixed + CC1's
    3,000 + CC2's 1,800: the price is PK's 11 x 3.50 + 6 = C$44.50, not CC2's C$32."""
    price = _lowest(day, he, heat_rates, more=False)
    if FLOOR < price < CAP and abs(_excess(price, day, he, heat_rates)) < 1e-9:
        return _lowest(day, he, heat_rates, more=True)
    return price


@dataclass
class Truth:
    """`synthetic_backcast.da_energy` writes a world's components; this world is its reference price only."""

    heat_rates: dict[str, float] | None = None

    def components(self, day: date, he: int, loc: str, step: float = 0.0):
        p = round(solve(day, he, self.heat_rates), 2)
        return p, p, 0.0, 0.0


def _totals(day: date, created: str) -> str:
    body = [f"<DeliveryDate>{day.isoformat()}</DeliveryDate>", "<Energies>"]
    for he in range(1, 25):
        body += ["<HourlyEnergy>", f"<DeliveryHour>{he}</DeliveryHour>"]
        for q, v in (("Total Energy", ENERGY[he]), ("Total Load", ENERGY[he] - 300.5), ("Total Loss", 300.5),
                     ("Total Dispatch Load", 210.0)):
            body += ["<MQ>", f"<MarketQuantity>{q}</MarketQuantity>", f"<EnergyMW>{v:g}</EnergyMW>", "</MQ>"]
        body.append("</HourlyEnergy>")
    body.append("</Energies>")
    return S.xml("DATotals", "Day-Ahead Totals Report", created, body)


def _gen_output(day: date, created: str, hours: int = 24) -> str:
    body = [f"<Date>{day.isoformat()}</Date>", "<Generators>"]
    units = [(f"{fuel[:3]}-G1", fuel, mw + (WIND_UP[day] if fuel == "WIND" else 0.0), 0.0) for fuel, mw in FIXED.items()]
    units += [(name, "GAS", 0.0, mw) for name, mw in GAS_UNITS]
    for name, fuel, output, avail in units:
        body += ["<Generator>", f"<GeneratorName>{name}</GeneratorName>", f"<FuelType>{fuel}</FuelType>"]
        for outer, inner, mw in (("Outputs", "Output", output), ("Capabilities", "Capability", avail),
                                 ("Capacities", "AvailCapacity", avail)):
            body.append(f"<{outer}>")
            for he in range(1, hours + 1):
                body += [f"<{inner}>", f"<Hour>{he}</Hour>", f"<EnergyMW>{mw:g}</EnergyMW>", f"</{inner}>"]
            body.append(f"</{outer}>")
        body.append("</Generator>")
    body += ["</Generators>"]
    return S.xml("GenOutputCapability", "Generators Output and Capability Report", created, body, stylesheet="t1-4",
                 schema="r3", imo=True, revision="4")


def _limits(day: date, created: str) -> str:
    body = [f"<DeliveryDate>{day.isoformat()}</DeliveryDate>"]
    limit = TIE[4]
    for suffix, sign in (("N", 1), ("X", -1)):
        body += ["<IntertieZonalEnergies>", f"<IntertieZoneName>{TIE[0]}{suffix}</IntertieZoneName>"]
        for he in range(1, 25):
            mw = sign * (9999 if he == UNBOUNDED_HOUR else limit)
            body += ["<HourlyEnergy>", f"<DeliveryHour>{he}</DeliveryHour>", f"<EnergyMW>{mw:g}</EnergyMW>", "</HourlyEnergy>"]
        body.append("</IntertieZonalEnergies>")
    return S.xml("DAIntertieSchedLimits2", "Day-Ahead Intertie Scheduling Limits", created, body)


def _virtual(day: date, created: str) -> str:
    """DAVirtualTransactions with one hub and the all-hub totals; `Total Supply Scheduled` is `VIRTUAL`."""
    def lines(tag: str, net: str, he: int) -> list[str]:
        vs = VIRTUAL[he]
        out = []
        for kind, v in (("Total Load Bid", 40.0), ("Total Load Scheduled", -30.0), ("Total Supply Offered", vs + 50),
                        ("Total Supply Scheduled", vs), (net, vs - 30.0)):
            out += [f"<{tag}>", f"<Type>{kind}</Type>", f"<Value>{v:g}</Value>", f"</{tag}>"]
        return out

    body = ["<DayAheadVT>", f"<DeliveryDate>{day.isoformat()}</DeliveryDate>", "<ZonalTransactions>",
            "<ZoneName>EAST:HUB</ZoneName>"]
    for he in range(1, 25):
        body += ["<HourlyTransactions>", f"<DeliveryHour>{he}</DeliveryHour>", *lines("Transactions", "Net Scheduled", he),
                 "</HourlyTransactions>"]
    body += ["</ZonalTransactions>", "<VTTotals>"]
    for he in range(1, 25):
        body += ["<HourlyTotalTransactions>", f"<DeliveryHour>{he}</DeliveryHour>",
                 *lines("TotalTransactions", "Total Net Scheduled", he), "</HourlyTotalTransactions>"]
    body += ["</VTTotals>", "</DayAheadVT>"]
    return S.xml("DAVirtualTransactions", "Day-Ahead Virtual Transactions(Total) Report", created, body)


STACK_CSV = "tranche,fuel,share,heat_rate,vom,source\n" + "".join(
    f"{tid},{fuel},{share},{hr},{vom},invented for this test\n" for tid, fuel, share, hr, vom in TRANCHES)
TIES_CSV = ("zone,neighbour,hurdle,slope,import_limit,export_limit,source\n"
            f"{TIE[0]},{TIE[1]},{TIE[2]},{TIE[3]},{TIE[4]},{TIE[4]},invented for this test\n")


def fuel_csv(day_basis: str = "published") -> str:
    source = "invented gas hub" if day_basis == "published" else ""
    return "day,fuel,price,basis,source\n" + "".join(f"{d},GAS,{p},{day_basis},{source}\n" for d, p in GAS.items())


def neighbour_csv(basis: str = "inferred") -> str:
    lines = ["day,hour,neighbour,price,basis,source"]
    for d, p in NEIGHBOUR.items():
        lines += [f"{d},{he},{TIE[1]},{p},{basis},invented neighbour" for he in range(1, 25)]
    return "\n".join(lines) + "\n"


def write(files: Path, folder: Path, truth: Truth | None = None) -> None:
    """The world's IESO-format files under `files` and its input files under `folder`."""
    truth = truth or Truth()
    files.mkdir(parents=True, exist_ok=True)
    folder.mkdir(parents=True, exist_ok=True)
    S.mark(files)
    for day in DAYS:
        stamp, iso = f"{day:%Y%m%d}", day.isoformat()
        (files / f"PUB_DAHourlyEnergyLMP_{stamp}_v1.csv").write_bytes(W.da_energy(truth, day, f"{day:%Y/%m/%d} 13:30:00").encode("utf-8"))
        (files / f"PUB_DATotals_{stamp}.xml").write_bytes(_totals(day, f"{iso}T13:32:00").encode("utf-8"))
        (files / f"PUB_GenOutputCapability_{stamp}_v24.xml").write_bytes(_gen_output(day, f"{iso}T23:59:00").encode("utf-8"))
        (files / f"PUB_DAIntertieSchedLimits2_{stamp}.xml").write_bytes(_limits(day, f"{iso}T13:30:10").encode("utf-8"))
        (files / f"PUB_DAVirtualTransactions_{stamp}.xml").write_bytes(_virtual(day, f"{iso}T13:31:47").encode("utf-8"))
    (folder / "stack.csv").write_text(STACK_CSV, encoding="utf-8")
    (folder / "ties.csv").write_text(TIES_CSV, encoding="utf-8")
    (folder / "fuel_prices.csv").write_text(fuel_csv(), encoding="utf-8")
    (folder / "neighbour_prices.csv").write_text(neighbour_csv(), encoding="utf-8")
