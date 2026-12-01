"""Binding and activated constraints with shadow prices (products `spp.da-bc`, `spp.rtbm-bc`,
`spp.effective-limits`).

- **DA**: `Interval, GMTIntervalEnd, Constraint Name, Constraint Type, NERCID, State, Shadow Price, Monitored Facility,
  Contingent Facility, Contingency Name, Interconnect`.
- **RTBM**: `..., NERCID, TLR Level, State, Shadow Price, Monitored Facility, Contingent Facility, Source Limit, Real
  Time Effective Limit, Initial Effective Limit, Interconnect`. These limit columns are the only public RT limits
  since the Effective Limits listing ended on 2026-03-31; there is **no flow column**.
- **Effective limits** (2022-04 to 2026-03-31): the RT columns, spelled `Realtime Effective Limit`, without
  `Interconnect`, and for activated constraints that did not bind too (`State` ACTIVATED).

Shadow prices are $/MWh as published, with the file's sign. Whether one is VRL-priced (a penalty, not a redispatch
cost) is `rules.vrl.classify`'s call, not this adapter's. Several rows of one constraint in one interval are
normal (one per contingency); a repeated (constraint, monitored, contingent) row is a `duplicate` issue.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from ._read import FormatError, Issue, Parsed, num, read_table, series_issues, text, timed

PRODUCTS = {"spp.da-bc": ("da", 3600), "spp.rtbm-bc": ("rt", 300), "spp.effective-limits": ("rt", 300)}


@dataclass(frozen=True, slots=True)
class ConstraintRecord:
    interval_end: datetime
    market: str  # da | rt
    name: str
    type: str  # FG (flowgate), MA, MCE, ...
    nerc_id: str
    state: str  # BINDING, ACTIVATED, ...
    shadow_price: float | None
    monitored: str
    contingent: str
    contingency: str = ""
    interconnect: str = ""
    tlr_level: str = ""
    source_limit: float | None = None
    rt_effective_limit: float | None = None
    initial_effective_limit: float | None = None


def _opt(t, cells, *names) -> str:
    for n in names:
        if t.has(n):
            return text(cells[t.col(n)])
    return ""


def _optnum(t, cells, ln, *names) -> float | None:
    for n in names:
        if t.has(n):
            return num(cells[t.col(n)], t.name, ln)
    return None


def parse(source, product: str, *, day: date | None = None, name: str = "", version: str | None = None
          ) -> Parsed[ConstraintRecord]:
    if product not in PRODUCTS:
        raise FormatError(f"{product!r} is not a constraint product ({', '.join(PRODUCTS)})")
    market, seconds = PRODUCTS[product]
    t = read_table(source, ["GMTIntervalEnd", "Constraint Name", "Shadow Price", "Monitored Facility"], name=name)
    cn, cs, cm = t.col("Constraint Name"), t.col("Shadow Price"), t.col("Monitored Facility")
    issues: list[Issue] = []
    recs, keyed = [], []
    for ln, end, cells in timed(t, ["GMTIntervalEnd"], ["Interval"], issues, key=lambda c: text(c[cn])):
        n = text(cells[cn])
        if not n:
            raise FormatError(f"{t.name}: line {ln}: empty Constraint Name")
        r = ConstraintRecord(
            end, market, n, _opt(t, cells, "Constraint Type"), _opt(t, cells, "NERCID"), _opt(t, cells, "State"),
            num(cells[cs], t.name, ln), text(cells[cm]), _opt(t, cells, "Contingent Facility"),
            _opt(t, cells, "Contingency Name"), _opt(t, cells, "Interconnect"), _opt(t, cells, "TLR Level"),
            _optnum(t, cells, ln, "Source Limit"),
            _optnum(t, cells, ln, "Real Time Effective Limit", "Realtime Effective Limit"),
            _optnum(t, cells, ln, "Initial Effective Limit"))
        recs.append(r)
        keyed.append((f"{n}|{r.monitored}|{r.contingent}|{r.contingency}", end, ln))
    issues.extend(series_issues(keyed, seconds))  # constraints bind in some intervals only: no completeness check
    return Parsed(product, tuple(recs), tuple(issues), t.name, day, version)


def key(r: ConstraintRecord):
    return (r.market, r.name, r.monitored, r.contingent, r.contingency, r.interval_end)
