"""What rung E2 needs that IESO does not publish: the folder `$CHATLMP_IESO_FUNDAMENTAL`, filled by a person.

Heat rates, the split of the gas fleet into tranches and the modelled intertie response are not public. Fuel prices and
neighbours' prices are, but nothing here fetches them or decides which public series to use. So each comes from a CSV:

| File | One row per | Columns |
|---|---|---|
| `stack.csv` | thermal tranche | `tranche,fuel,share,heat_rate,vom,source` |
| `fuel_prices.csv` | day and fuel | `day,fuel,price,basis,source` |
| `ties.csv` | intertie zone | `zone,neighbour,hurdle,slope,import_limit,export_limit,source` |
| `neighbour_prices.csv` | day, hour-ending and neighbour | `day,hour,neighbour,price,basis,source` |
| `output_prices.csv` (optional) | kind of published output | `kind,price,source` |

- `share` is the fraction of the hour's published available capacity of that fuel in the tranche. `heat_rate` is
  MMBtu/MWh, from 3.412 (100% efficient) to 50 (a figure in Btu/kWh is refused, naming the unit), `vom` and the prices
  C$/MWh, a fuel price C$/MMBtu, `fuel` IESO's `FuelType` name (`GAS`).
- Every price here is in Canadian dollars and nothing converts them: a fuel or neighbour price quoted in US dollars goes in
  converted.
- `import_limit` and `export_limit` are MW magnitudes, used only where IESO publishes no limit for the zone (9999).
- A kind listed in `output_prices.csv` (`HYDRO`, say) is offered at that assumed price instead of taken as a fixed block.
- **Basis.** Fuel and neighbour prices carry `basis`: `published` must name its `source`, and an empty basis is
  `inferred`. Everything else in these files is an assumption of the model and is always inferred.

Anything malformed raises `InputError` naming the file and the row. Nothing here contacts a host.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from chatlmp_markets.backcast.fundamental import FundamentalError, Sourced, inferred

ENV = "CHATLMP_IESO_FUNDAMENTAL"
STACK, FUEL, TIES, NEIGHBOUR, OUTPUT = "stack.csv", "fuel_prices.csv", "ties.csv", "neighbour_prices.csv", "output_prices.csv"
COLUMNS = {STACK: ("tranche", "fuel", "share", "heat_rate", "vom", "source"),
           FUEL: ("day", "fuel", "price", "basis", "source"),
           TIES: ("zone", "neighbour", "hurdle", "slope", "import_limit", "export_limit", "source"),
           NEIGHBOUR: ("day", "hour", "neighbour", "price", "basis", "source"),
           OUTPUT: ("kind", "price", "source")}
REQUIRED = (STACK, FUEL, TIES, NEIGHBOUR)


class InputError(ValueError):
    """A fundamental-mode input that cannot be used, named by file and row."""


@dataclass(frozen=True)
class Tranche:
    id: str
    fuel: str
    share: float
    heat_rate: float
    vom: float
    source: str


@dataclass(frozen=True)
class Tie:
    zone: str
    neighbour: str
    hurdle: float
    slope: float
    import_limit: float
    export_limit: float
    source: str


@dataclass(frozen=True)
class Assumptions:
    """Every value of the folder (module docstring)."""

    tranches: tuple[Tranche, ...]
    fuels: Mapping[tuple[dt.date, str], Sourced]
    ties: tuple[Tie, ...]
    neighbours: Mapping[tuple[dt.date, int, str], Sourced]
    output_prices: Mapping[str, Sourced]

    def inferred_names(self) -> list[str]:
        """What is inferred, for `provenance.inferred` (one line per kind of input)."""
        out: list[str] = []
        for t in self.tranches:
            out += [f"{t.id}.heat_rate", f"{t.id}.vom", f"{t.id}.availability (its share of the published {t.fuel} capacity)"]
        for tie in self.ties:
            out += [f"{tie.zone}.hurdle", f"{tie.zone}.slope"]
        out += [f"{k}.price" for k in sorted(self.output_prices)]
        for what, rows in (("fuel price", self.fuels), ("neighbour price", self.neighbours)):
            names = sorted({key[-1] for key, v in rows.items() if v.inferred})
            out += [f"{what} of {name}, where its row is not labelled published" for name in names]
        return out


def _table(text: str, name: str) -> list[dict[str, str]]:
    want = COLUMNS[name]
    try:
        rows = list(csv.reader(io.StringIO(text.lstrip("\ufeff"))))
    except csv.Error as e:
        raise InputError(f"{name}: not a readable CSV ({e})") from None
    if not rows or tuple(c.strip() for c in rows[0]) != want:
        raise InputError(f"{name}: the header must be {','.join(want)}, got {','.join(rows[0]) if rows else 'nothing'}")
    out = []
    for i, row in enumerate(rows[1:], 2):
        if not any(c.strip() for c in row):
            continue
        if len(row) != len(want):
            raise InputError(f"{name} line {i}: {len(row)} fields, expected {len(want)}")
        out.append({"": str(i), **{k: v.strip() for k, v in zip(want, row)}})
    return out


def _number(row: dict, key: str, name: str, *, low: float | None = None, high: float | None = None) -> float:
    at = f"{name} line {row['']}"
    try:
        v = float(row[key])
    except ValueError:
        raise InputError(f"{at}: {key} {row[key]!r} is not a number") from None
    if not math.isfinite(v):
        raise InputError(f"{at}: {key} must be finite")
    if (low is not None and v < low) or (high is not None and v > high):
        raise InputError(f"{at}: {key} {v:g} is out of range")
    return v


def _text(row: dict, key: str, name: str) -> str:
    if not row[key]:
        raise InputError(f"{name} line {row['']}: {key} is empty")
    return row[key]


def _day(row: dict, name: str) -> dt.date:
    try:
        return dt.date.fromisoformat(row["day"])
    except ValueError:
        raise InputError(f"{name} line {row['']}: day {row['day']!r} is not a date (YYYY-MM-DD)") from None


def _hour(row: dict, name: str) -> int:
    at = f"{name} line {row['']}"
    try:
        h = int(row["hour"])
    except ValueError:
        raise InputError(f"{at}: hour {row['hour']!r} is not a whole number") from None
    if not 1 <= h <= 24:
        raise InputError(f"{at}: hour {h} is not an hour-ending 1 to 24")
    return h


def _sourced(row: dict, value: float, name: str) -> Sourced:
    basis = row["basis"] or "inferred"
    if basis not in ("published", "inferred"):
        raise InputError(f"{name} line {row['']}: basis {basis!r} must be published or inferred")
    try:
        return Sourced(value, basis, row["source"] or None)
    except FundamentalError as e:
        raise InputError(f"{name} line {row['']}: {e}") from None


def _once(seen: set, key, row: dict, name: str) -> None:
    if key in seen:
        raise InputError(f"{name} line {row['']}: {key!r} is repeated")
    seen.add(key)


# A heat rate is MMBtu/MWh. 3.412 MMBtu is the heat in one MWh (a plant 100% efficient), so less is impossible; 50 is 7%
# efficient, beyond any thermal plant. A figure in Btu/kWh (7,000 for a good combined cycle) is outside, and is named.
HEAT_RATE = (3.412, 50.0)


def _heat_rate(row: dict) -> float:
    v = _number(row, "heat_rate", STACK)
    low, high = HEAT_RATE
    if not low <= v <= high:
        hint = f"; {v:g} reads as Btu/kWh: divide by 1,000 ({v / 1000:g} MMBtu/MWh)" if 1000 * low <= v <= 1000 * high else ""
        raise InputError(f"{STACK} line {row['']}: heat_rate {v:g} is outside {low:g} to {high:g} MMBtu/MWh{hint}")
    return v


def parse_stack(text: str) -> tuple[Tranche, ...]:
    out, seen, shares = [], set(), {}
    for row in _table(text, STACK):
        tid = _text(row, "tranche", STACK)
        _once(seen, tid, row, STACK)
        fuel = _text(row, "fuel", STACK)
        t = Tranche(tid, fuel, _number(row, "share", STACK, low=0.0, high=1.0), _heat_rate(row),
                    _number(row, "vom", STACK, low=0.0), _text(row, "source", STACK))
        shares[fuel] = shares.get(fuel, 0.0) + t.share
        out.append(t)
    if not out:
        raise InputError(f"{STACK}: no tranches")
    over = {k: v for k, v in shares.items() if v > 1.0 + 1e-9}
    if over:
        raise InputError(f"{STACK}: the shares of a fuel add to more than 1: {over}")
    return tuple(out)


def parse_fuel_prices(text: str) -> dict[tuple[dt.date, str], Sourced]:
    out, seen = {}, set()
    for row in _table(text, FUEL):
        key = (_day(row, FUEL), _text(row, "fuel", FUEL))
        _once(seen, key, row, FUEL)
        out[key] = _sourced(row, _number(row, "price", FUEL, low=0.0), FUEL)
    return out


def parse_ties(text: str) -> tuple[Tie, ...]:
    out, seen = [], set()
    for row in _table(text, TIES):
        zone = _text(row, "zone", TIES)
        _once(seen, zone, row, TIES)
        out.append(Tie(zone, _text(row, "neighbour", TIES), _number(row, "hurdle", TIES, low=0.0),
                       _number(row, "slope", TIES, low=0.0), _number(row, "import_limit", TIES, low=0.0),
                       _number(row, "export_limit", TIES, low=0.0), _text(row, "source", TIES)))
    return tuple(out)


def parse_neighbour_prices(text: str) -> dict[tuple[dt.date, int, str], Sourced]:
    out, seen = {}, set()
    for row in _table(text, NEIGHBOUR):
        key = (_day(row, NEIGHBOUR), _hour(row, NEIGHBOUR), _text(row, "neighbour", NEIGHBOUR))
        _once(seen, key, row, NEIGHBOUR)
        out[key] = _sourced(row, _number(row, "price", NEIGHBOUR), NEIGHBOUR)
    return out


def parse_output_prices(text: str) -> dict[str, Sourced]:
    out, seen = {}, set()
    for row in _table(text, OUTPUT):
        kind = _text(row, "kind", OUTPUT)
        _once(seen, kind, row, OUTPUT)
        out[kind] = inferred(_number(row, "price", OUTPUT), _text(row, "source", OUTPUT))
    return out


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as e:
        raise InputError(f"{path.name}: could not be read ({e})") from None


def load(folder: Path) -> Assumptions:
    """Read the folder (module docstring); `InputError` when a file is missing or malformed."""
    missing = [n for n in REQUIRED if not (folder / n).is_file()]
    if missing:
        raise InputError(f"missing {', '.join(missing)}")
    prices = parse_output_prices(_read(folder / OUTPUT)) if (folder / OUTPUT).is_file() else {}
    return Assumptions(parse_stack(_read(folder / STACK)), parse_fuel_prices(_read(folder / FUEL)),
                       parse_ties(_read(folder / TIES)), parse_neighbour_prices(_read(folder / NEIGHBOUR)), prices)


def files(folder: Path) -> list[Path]:
    """The folder's input files that exist, in a fixed order."""
    return [folder / n for n in (*REQUIRED, OUTPUT) if (folder / n).is_file()]
