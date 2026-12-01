"""A toy market hour model for the harness tests: a price per hour from its options, with a log of every hour it
clears (to count re-clears), an optional hang (to kill a run mid-way), and a day-to-day control in `finalize`.
Synthetic: no market data."""
from __future__ import annotations

import datetime as dt
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

from chatlmp_markets.timeline import hours_in_day


@dataclass(frozen=True)
class ToyOptions:
    adder: float = 0.0
    pin: frozenset = frozenset()


@dataclass
class ToyModel:
    """Implements chatlmp_markets.backcast.HourModel."""

    folder: str                       # where the engine source, the inputs and the call log live
    day_list: tuple = ()
    market: str = "toy"
    variants: dict = field(default_factory=lambda: {"base": ToyOptions(), "plus": ToyOptions(adder=1.0)})
    default_variant: str = "base"
    hang_on: str | None = None        # ISO day whose clearing blocks (after a signal file is written)
    no_inputs: tuple = ()             # ISO days without inputs

    def engine_sources(self):
        return {"engine.py": Path(self.folder) / "engine.py"}

    def days(self):
        return list(self.day_list)

    def hours(self, day):
        n = hours_in_day(day, "CPT")
        return [h for h in range(1, 25) if not (n == 23 and h == 3)]

    def inputs_key(self, variant, day):
        if day.isoformat() in self.no_inputs:
            return None
        inp = Path(self.folder) / "inputs.txt"
        return {"package": f"pkg-{day.isoformat()}", "inputs": inp.read_text() if inp.exists() else ""}

    def run_hours(self, variant, day, hours):
        opt = self.variants[variant]
        with open(Path(self.folder) / "calls.log", "a") as fh:
            for h in hours:
                fh.write(f"{variant} {day.isoformat()} {h}\n")
        if self.hang_on == day.isoformat():
            (Path(self.folder) / "hanging").write_text(str(os.getpid()))
            time.sleep(120)
        return [{"hour": h, "price": 20.0 + h + day.day + opt.adder} for h in hours]

    def finalize(self, day, rows, prev):
        rows = rows.copy()
        rows["prev_mean"] = float(prev["price"].mean()) if prev is not None else float("nan")
        return rows

    def hour_class(self, row):
        return "normal"


def calls(folder) -> list[tuple[str, str, int]]:
    p = Path(folder) / "calls.log"
    if not p.exists():
        return []
    return [(a, b, int(c)) for a, b, c in (line.split() for line in p.read_text().splitlines())]


def setup(folder) -> None:
    Path(folder).mkdir(parents=True, exist_ok=True)
    (Path(folder) / "engine.py").write_text("ENGINE = 1\n")


DAYS = (dt.date(2026, 3, 7), dt.date(2026, 3, 8), dt.date(2026, 3, 9))  # 2026-03-08: spring forward in CPT
