"""MISO's rule modules.

| Module | What it holds |
|---|---|
| `schedules` | Tariff Schedules 28, 28A, 28B, 28C by date: reserve demand curves and penalty classes |
| `circuit_breakers` | Pricing VOLL and the price circuit breakers (from 2025-09-30) |
| `rdt` | The North/Central-South Sub-Regional Power Balance Constraint as an injection row; regional prices |
| `elmp` | ELMP fast-start eligibility, amortized cost, Proxy Offer floors |
| `aggregates` | Equal-weight trading hubs and OD-7 load-zone weights |
| `interfaces` | The external-generator interface rule, Manitoba Hydro, proxy BAs and the PJM common interface |
| `decompose` | LMP = MEC + MLC + MCC with MEC derived; loss factors |
| `runs` | The market's runs and passes on the clearing core: penalty table, transforms, chains and pass graphs |

Each module's docstring states its sources, what it implements on the frozen chatlmp-markets interfaces, and what
the shared engine must still provide. Each lists the parameter keys it reads in `KEYS`.
"""
from . import aggregates, circuit_breakers, decompose, elmp, interfaces, rdt, runs, schedules

MODULES = (schedules, circuit_breakers, rdt, elmp, aggregates, interfaces, decompose, runs)
