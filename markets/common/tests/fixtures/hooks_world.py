"""Synthetic providers for what the market packages asked of chatlmp-markets (`tests/test_markets_ops_hooks.py`).

- `fx_multi` is `fx_full` with a second price source, its own bars, and every package hook: notes, next steps, its own
  no-data reason, the credit its terms require, a constraint table per source with market-to-market rows, and findings
  from the adapter.
- `fx_legacy_src` lists the second source too, but its `constraints(day)` and `vintage(what, day)` take no source.
- `fx_rt_only` is `fx_multi` with prices of the second source only: its default source has no day on file.

Invented numbers only; no market's data.
"""
from __future__ import annotations

from dataclasses import replace

from chatlmp_markets.data import Read
from chatlmp_markets.model import Rung
from markets_world import DAYS, FullData, case, full_market  # noqa: F401 - `case` is re-exported for the tests

RT = "rt_fx"
LONG_NOTE = "x" * 500
MARKET_NOTE = "Hub prices settle on the day-ahead file here."
SECOND_NOTE = "The zone rows are published a day late."
NEXT_LINE = "chatlmp fx multi-thing --help"
CREDIT = "Source: the invented fx exchange, whose invented terms ask for this line on whatever shows its data"


def _with_rt(m, id_: str):
    e0, e1 = (dict(r.config) for r in m.ladder[:2])
    base = {k: e0[k] for k in ("source", "price")}
    rt = {**base, "source": RT, "bars": {"identity": {"stat": "p99", "le": 777.0, "min_n": 1}}}
    e1["by_source"] = {RT: {"bars": {"congestion_*": {"stat": "p99", "le": 555.0, "min_n": 1}}, "holdout_every": 3}}
    ladder = (Rung("E0", m.ladder[0].metric, m.ladder[0].bar, config={**e0, "extra_sources": (rt,)}),
              Rung("E1", m.ladder[1].metric, m.ladder[1].bar, config=e1), *m.ladder[2:])
    src = e0["source"]
    components = tuple(replace(c, source_names={**dict(c.source_names), RT: c.source_names[src]},
                               sign={**dict(c.sign), RT: c.sign.get(src, 1)}) for c in m.components)
    return replace(m, id=id_, title=f"{id_} (two sources)", ladder=ladder, components=components)


def multi_market():
    return _with_rt(full_market(), "fx_multi")


def legacy_market():
    return _with_rt(full_market(), "fx_legacy_src")


def rt_only_market():
    return _with_rt(full_market(), "fx_rt_only")


class MultiData(FullData):
    """Real time prices on the second day only; its constraint table is its own, and marks market-to-market rows."""

    def price_days(self, price_source=None):
        return DAYS[1:] if price_source == RT else DAYS

    def prices(self, day, source=None):
        got = super().prices(day, None if source == RT else source)
        return None if got is None else Read(got, (f"prices: a finding about {source} on {day}",))

    def constraints(self, day, price_source=None):
        got = super().constraints(day)
        if got is None:
            return None
        got = got.assign(m2m=[i % 2 == 0 for i in range(len(got))])
        if price_source == RT:
            got = got.iloc[: max(1, len(got) // 2)].reset_index(drop=True)
        return Read(got, (f"constraints: a finding about {price_source} on {day}",))

    def vintage(self, what, day=None, price_source=None):
        return {"what": what, "day": day.isoformat() if day else None, "source": price_source}

    def no_data_reason(self, what, day=None, source=None):
        return f"this market's tables build no day before {DAYS[1]}" if what == "prices" and day is not None and day < DAYS[1] else None

    def notes(self, op):
        return (MARKET_NOTE, SECOND_NOTE) if op == "markets.decompose" else ()

    def next_steps(self, op):
        return (NEXT_LINE,) if op == "markets.decompose" else ()

    def credit(self):
        return CREDIT


class RtOnlyData(MultiData):
    """Prices of the second source only: the default source has no day on file (a user's files of one product)."""

    def price_days(self, price_source=None):
        return DAYS if price_source == RT else ()


class ProcessData(FullData):
    """A package whose own second argument means something else (`constraints(day, source=<its file>)`), as PJM's does."""

    def constraints(self, day, source="its own constraint file"):
        assert source == "its own constraint file", "the op must not pass a price source through a package's own argument"
        return super().constraints(day)

    def price_days(self, source="its own file"):
        assert source == "its own file"
        return DAYS


class LegacyData(FullData):
    def price_days(self):
        return DAYS

    def prices(self, day, source=None):
        return super().prices(day, None if source == RT else source)

    def notes(self, op):
        return (LONG_NOTE, "A second statement.") if op == "markets.losses" else ()
