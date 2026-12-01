"""Transmission constraint penalty factors, per run.

Source: OA Sch.1 §5.6 (page eff 2023-06-01, ER26-1099), §5.6.1(b), §5.6.3; M11 §2.17; FERC order ER19-323 (defaults
from 2019-02-01). Rows: `params/penalties.csv`.

The rules:
- day-ahead: $30,000 in the dispatch run, $2,000 in the pricing run, for every constraint inside PJM's metered
  boundaries, market-to-market ones included (§5.6.2); penalties guarantee feasibility and are not used to determine
  the marginal value while the constraint is controllable at or below them;
- real time: $2,000 for internal constraints; market-to-market constraints $1,000 (OA) or a jointly agreed value.
  Manual 11 still says $2,000 (open), kept as `tcpf.rt_m2m_manual11_reading`;
- PJM may revise a constraint's factor: (system energy + loss + congestion of all binding constraints - incremental
  offer) / dfax, "using a typical 25% buffer" (how the buffer applies is not stated; see params/KEYS.md "Gaps").

The market definition's runs name a penalty table (`Run.penalties`); `TABLES` maps each to the penalty classes per
constraint class. What the shared engine must provide: resolution of `Run.penalties` to classes per
constraint class, and the per-dual `penalty_priced` flag. The `rac` table is left unresolved: no source gives RAC's
factors.
"""
from __future__ import annotations

from datetime import date

from ..market import PENALTY_KEYS
from . import get

READS = tuple(PENALTY_KEYS.values()) + ("tcpf.rt_m2m_manual11_reading", "tcpf.penalty_never_sets_marginal_value_if_controllable")

# run penalty table -> constraint class -> the market's penalty class id; None: no source (params/KEYS.md "Gaps").
# Day ahead the default covers every constraint inside PJM's metered boundaries "including market-to-market coordinated
# constraints" (OA Sch.1 §5.6.2), so `m2m` takes the same factor as `internal` in both day-ahead runs.
TABLES: dict[str, dict[str, str] | None] = {
    "da_dispatch": {"internal": "da_dispatch", "m2m": "da_dispatch"},
    "da_pricing": {"internal": "da_pricing", "m2m": "da_pricing"},
    "rt": {"internal": "rt_internal", "m2m": "rt_m2m"},
    "rac": None,
}
# The constraint classes a network row of a PJM clear must carry: the engine's default class (`base`) matches no table,
# so such a row would clear hard; `backcast/runs.py` refuses it by name.
CLASSES = frozenset(c for classes in TABLES.values() if classes for c in classes)


def factor(t, day: date, table: str, constraint_class: str = "internal", m2m_reading: str = "oa") -> float:
    """The default penalty factor of a constraint class in a run's penalty table. `m2m_reading="manual11"` gives the
    Manual 11 value for comparison (the two documents disagree)."""
    classes = TABLES[table]
    if classes is None:
        raise LookupError(f"penalty table {table!r} has no cited factors (params/KEYS.md, Gaps)")
    cid = classes[constraint_class]
    key = "tcpf.rt_m2m_manual11_reading" if (cid == "rt_m2m" and m2m_reading == "manual11") else PENALTY_KEYS[cid]
    return float(get(t, key, day))


def da_pair(t, day: date) -> tuple[float, float]:
    """(dispatch-run, pricing-run) day-ahead factors."""
    return factor(t, day, "da_dispatch"), factor(t, day, "da_pricing")


def penalty_priced(t, day: date, shadow_price: float, penalty: float, tol: float = 1e-6) -> bool:
    """Whether a constraint's marginal value is its penalty (it could not be controlled at or below it)."""
    if not get(t, "tcpf.penalty_never_sets_marginal_value_if_controllable", day):
        raise ValueError("the penalty rule changed; review rules/penalties.py")
    return abs(shadow_price) >= penalty - tol


def revised_factor_base(system_energy: float, loss: float, congestion_all_binding: float, incremental_offer: float,
                        dfax: float) -> float:
    """OA Sch.1 §5.6.3's revised factor before the buffer: (SEP + loss + congestion - incremental offer) / dfax."""
    if dfax == 0:
        raise ZeroDivisionError("dfax is 0: the resource does not relieve the constraint")
    return (system_energy + loss + congestion_all_binding - incremental_offer) / dfax
