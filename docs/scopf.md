# Security-constrained dispatch with reserves (SCOPF)

*Part of the [Chat LMP documentation](index.md).*

> **Engine:** Chat LMP's own kernels solve this by default, on the case's PyPSA Network; `--engine pypsa` (or the Lab panel's engine rows) runs PyPSA's solvers instead, for comparison ([pypsa.md](pypsa.md#the-end-state)).

The OPF tool's **Security-constrained** mode, the `scopf` command of the CLI and MCP server, and
`POST /api/sessions/{sid}/scopf` all run one constraint-generation loop (`packages/solver/src/chatlmp/engine/scopf.py`) over
one of two LPs: the kernel's LP on the case's array view (`engine = kernel`, the default) or, when asked, PyPSA's own
LOPF on its `pypsa.Network` (`engine = pypsa`, `pypsa_model/scopf.py`); they reach the same certified optimum ("Two
engines" below). It is a DC-OPF that stays within every monitored limit in the base case and after every contingency
in the set. It can co-optimise energy with ERCOT's five ancillary services, and it prices any limit that no dispatch
can meet at Att. P penalties.
Every run solves its shift factors from the loaded network's topology. **Nothing is learned** (a design rule).

## The model

    min  Σ energy offer cost + Σ AS offer cost − Σ AS demand value + Σ penalty · violation
    s.t. Σ_{units in island} p = load of the island                               λ per island
         flow of element e after contingency c  ≤  limit_e + violation_e          for every (e, c) in the LP
         Σ_units r_q − AS demand bought_q = 0                                     MCPC_q
         p + Σ up-AS ≤ Pmax,  p − RegDown ≥ Pmin,  0 ≤ r_q ≤ capability_q

**Flows are exact DC post-contingency flows.** A row is `g·p + k`: `g` is the element's post-contingency shift
factor at each unit's bus, and `k` is the flow the loads (and phase shifts) cause. Both come from the sensitivity
service over the topology's single LU factor:

| Contingency | Shift factors |
|---|---|
| base case | PTDF rows |
| one branch | OTDF = PTDF_e + LODF_e,k · PTDF_k |
| one branch that islands buses (`islanding="include"`) | the intact PTDF, referenced in each part that stays live to that part's own reference (a transfer inside a part never crosses the bridge), and 0 on the buses de-energized, whose load and generation are lost. A part stays live with both generation and load, as an opened branch leaves it; its reference (the island's, if it holds it, else its largest unit) picks up the difference, as PSS/E and the N-1 engine assume. |
| a list entry (`.con`): several branches, units, or both | multi-element LODF (Woodbury), or the re-factorized network when the set islands buses. A tripped unit's output is picked up by the reference. |

**Constraint generation.** The LP starts with no network rows. Each iteration:
1. Solve the LP.
2. Compute every monitored element's flow in the base case and after every contingency. The LODF blocks are
   kept between iterations when they fit in 2 GB.
3. Add the violated rows that are not in the LP yet, at most the worst three contingencies per element.

HiGHS re-solves from the previous basis. The run stops when nothing outside the LP is violated. The LP is then a
relaxation of the full formulation whose optimum is feasible for it, so its dispatch and duals are optimal for the
full formulation as well. The result reports this as `certified`. At the iteration cap (`max_iterations`, 40 by
default) the LP is solved once more with the rows the last iteration added, and that dispatch is scanned again: the
reported `max_violation` and `certified` are the returned dispatch's, and the extra solve is the log's last entry
(`final: true`). An uncertified run's status is "Iteration limit".

**What cannot be enforced.** Some (element, contingency) rows bind whatever the dispatch, such as a 345/138 kV
transformer outage feeding a load pocket. These are priced at Att. P App. 1 penalties: base case $350k–$1.05M/MWh
and contingency $300k–$1M/MWh, rising with voltage (`engine/scopf.py` `PENALTY`), or at one uniform $/MWh (`penalty`).
By default an element's contingency rows share one violation slack (`slack="element"`). An unenforceable element
then pays its penalty once, on its worst contingency, instead of once per outage that overloads it. On a large case
with many unenforceable elements, per-pair slacks (`slack="pair"`, ERCOT's literal form) can leave tens of thousands
of violated pairs and keep the run from converging, where the shared slack converges in a few iterations.

A run with pairs on penalty slack (`unenforced_pairs` > 0) is still `certified`, but its λ and LMPs carry penalty
prices; a run that monitors nothing (an unrated case such as IEEE 118, or a `monitor_min_kv` above every rated
branch) is certified trivially and equals a plain OPF. Every result says so in `notes` (the API, the CLI and the MCP
tool alike, from `engine/scopf.py` `result_notes`), and with lower-voltage pairs on penalty it suggests monitoring
only higher voltages (`--monitor-min-kv 345`).

**Prices.** LMP_b = λ − Σ_rows μ · SF_row[b]. λ is the energy component at the chosen reference (`reference`):
- `slack`: the case slack;
- `load`: the load-weighted price, a distributed reference as ERCOT uses.

The reference changes how the price splits into λ and congestion, not the LMPs. The model is lossless, so there is
no loss component. Each result lists the binding pairs with their shadow price ($/MWh), direction, post-contingency
flow, limit, violation and penalty.

## Two engines: the kernel's LP and PyPSA's LOPF

The loop, the monitored and contingency sets, the post-contingency flows of every scan (`PostFlows`), the penalties
and `certified` are the same for both. What differs is the LP the loop grows.

- **`pypsa`** (`pypsa_model/scopf.py`): the session's PyPSA solve copy (dead islands removed, as for `dc`, `ac` and
  `opf`; docs/pypsa.md) is prepared as the OPF's (out-of-service branches removed, `p_set` cleared, shunt conductance
  in the loads) and `n.optimize.create_model()` builds PyPSA's LOPF: a nodal balance per bus and Kirchhoff cycles
  over the branch flow variables `Line-s` and `Transformer-s` (sparse, phase shifts included: `topology.kirchhoff`).
  PyPSA's branch limits are removed: which elements are monitored, and at which limit, is the SCOPF's. Chat LMP's
  terms are then added to that linopy model before anything is solved: each unit's cost as segments (`gs-segment`,
  `gs-segment-sum`), the AS awards (`Generator-gs_reserve_<product>`), demand steps (`gs-reserve-<product>-demand`),
  balance rows (`gs-reserve-<product>-balance`, whose duals are the MCPCs) and headroom rows
  (`gs-reserve-headroom-up`, `-down`), and one violation slack per monitored element for its base-case rows and one
  for its contingency rows (`gs-scopf-violation`, at the penalties above). `m.matrices` goes to HiGHS once; each
  iteration appends its rows there and re-solves from the last basis (with Devex pricing, "What PyPSA's model
  costs" below).
- **`kernel`** (`engine/scopf.py`'s `LP`): the same dispatch assembled directly for HiGHS, with one balance row per
  island and no flow variables.

**How a row is written.** In the kernel's LP a row is over the units: the post-contingency shift factors at their
buses, with the loads' flow as a constant. PyPSA's LOPF has the base-case flows as variables, so there a row is the
scan's own arithmetic over them (`PostFlows.terms`): s_e + LODF_e,k·s_k after a single outage (for an islanding one,
the boundary transfer that replaces the island), the multi-element LODF over a list's branches, less each tripped
unit's output times its post-contingency shift factor; a list that islands buses has no LODF, so its row is
S·(the base-case injections) with S from the re-factorized network, each injection the divergence of the flows at
its bus. Either way the row is exact for every dispatch (tests/test_scopf_pypsa.py holds every kind to the
re-factorized network to 1e-8 MW). Because PyPSA's rows read the flows and not the units, every bus balance dual is
that bus's LMP, congestion included: `buses_t.marginal_price` is the price, not λ. λ is the LMP at the island's
reference (or the load-weighted LMP with `reference = load`), exactly as the kernel's balance dual is.

**What the run leaves.** The result carries the Network (`ScopfResult.network`, and the session's `last_network`):

| Where | What |
|---|---|
| `n.model` | the linopy model the run certified: PyPSA's LOPF, the terms above, the generated rows (`gs-scopf-flow`, one per (element, contingency, direction), named in `constraints["gs-scopf-flow"].attrs["pairs"]`) and, with `slack = pair`, their slacks (`gs-scopf-pair-violation`). Its own `m.matrices`, solved afresh, give the run's optimum and prices |
| `generators_t.p`, `lines_t.p0`/`p1`, `transformers_t.p0`/`p1`, `buses_t.marginal_price` | the dispatch, base-case flows and LMPs, written by PyPSA's `assign_solution` and `assign_duals` |
| `generators_t.gs_reserve_<product>` | each unit's AS award (MW) |
| `lines_t`/`transformers_t` `mu_upper`, `mu_lower` | shadow prices of base-case rows on single branches, PyPSA's signs (`mu_upper` ≤ 0) |
| `n.gs_scopf_pairs` | every row with a shadow price or a violation: element, branch, contingency, direction, shadow price, flow, limit, violation, penalty, iteration |
| `n.gs_reserves` | requirement, cleared MW and MCPC per AS product |

```python
from chatlmp.session import Session
from chatlmp.engine.scopf import ScopfOptions

s = Session("texas2k")
r = s.scopf(ScopfOptions(monitor_min_kv=345, reserves="fixed"), engine="pypsa")
n = r.network
n.buses_t.marginal_price      # LMPs; n.generators_t.gs_reserve_RRS: RRS awards
n.gs_scopf_pairs.head()       # binding (element, contingency) pairs
n.model.constraints["gs-scopf-flow"]   # the rows constraint generation added
```

**Which engine runs.** The kernel, by default; PyPSA's LOPF only when asked ([pypsa.md](pypsa.md) "The end state").
The lab row `engine_scopf` measures both engines on Texas2k and, like `engine_dc`, `engine_ac`
and `engine_opf`, is the accuracy gate on that default: a kernel that is not exact against PyPSA's LOPF sends the SCOPF
back to PyPSA until it is fixed (docs/pypsa.md "Engine defaults"). Ask for PyPSA per run with `--engine
pypsa` on the CLI, `engine` in the MCP tool and in the body of `POST .../scopf`, or `Session.scopf(..., engine=)`; per
session with the Lab panel's "Kernel SCOPF" row or `PUT .../approximations {"engine_scopf": "pypsa"}`; per process
with `CHATLMP_ENGINE=pypsa`. Every result names it: `engine` in the result and the API summary,
`provenance.engine` in the agent's output. Sweeps and tune run it on the kernel unless a scenario asks for PyPSA, and
the time series always runs the kernel's.

**What PyPSA's model costs.** The scans are the same on both engines; the LP is not. PyPSA's LOPF is built per run
(linopy, about 0.45 s on Texas2k) and is much larger than the kernel's: a balance row
per bus and a Kirchhoff row per cycle over every branch flow, against one balance row per island. Its first solve is
HiGHS's default (presolve, dual steepest edge). The re-solves after each iteration's rows use Devex pricing: with
steepest edge HiGHS first recomputes an exact weight for every basic row of that LP, which cost 153 ms per re-solve on
Texas2k for a handful of new rows, against 12 ms with Devex for the same optimum, and grows with the LP to seconds
on a large case. The session's PyPSA solve copy (dead islands removed, controls set) is prepared once per topology and
shared with `dc`, `ac` and `opf`; each run takes its own copy of it, which becomes the result's network. The run is
in-process, not in a short-lived child like a large PyPSA OPF can be (`pypsa_model/isolate.py`): its iterations stream
to the UI and its post-contingency flow model stays for the pair view. On Texas2k it peaks about 80 MB above the
kernel's run. "Speed" below has the times.

## Reserves (`reserves = off | fixed | asdc`)

Case files carry no AS offers, so `engine/reserves.py` builds documented studio defaults:
- **Capability:** a share of Pmax by fuel, about what the unit can ramp in the product's deployment time. Gas, for
  example, carries Reg 5%, RRS 10%, ECRS 20% and Non-Spin 40%; storage carries 100%; wind, solar and nuclear carry 0.
- **Offers:** `a + b ·` the unit's marginal cost at Pmin.
- **Requirements:** a summary of ERCOT's posted 2026 AS Plan: the median hourly quantity of each product over 2026,
  computed from the AS Plan reports ERCOT posts and redistributed as an analysis under ERCOT's Terms of Use (item 5;
  the values are `PLAN_2026` in `engine/reserves.py`). It is scaled down by load for cases smaller than 50 GW.
  `as_requirement` overrides it.
- **Demand:**
  - `fixed` buys the requirement, with a shortfall priced at the ASDC top price.
  - `asdc` buys against ERCOT's AS demand curves, rebuilt from the requirement by NP 4.4.12 (`engine/asdc.py`),
    with the AORDC fit parameters ERCOT posted for RTC+B go-live (the repository's THIRD_PARTY.md).

The MCPC of each product is the dual of its balance row. AS deliverability across the network is not modelled.
ERCOT's DAM does not model it either, beyond AS zones.

## Using it

- **UI:** OPF tool (P) → Mode **Security-constrained**. The options are:
  - Monitored (all, or a voltage class and up);
  - Contingencies (N-1, the imported `.con` list, or none);
  - Reserves;
  - the λ reference;
  - the violation price (Att. P or $5,000).

  Iterations stream in while it runs. The table lists binding pairs by shadow price, and unenforceable ones are
  flagged. Clicking a pair marks the monitored element in the overload colour and the contingency in the
  highlight colour, and draws the post-contingency flows at the SCOPF dispatch. The LMP contour and the map's
  binding branches come from the run.
- **CLI / MCP:** `chatlmp scopf --case texas2k --monitor-min-kv 345 --reserves asdc`. It runs as a job (`sc-…`),
  is cached by run hash, and gives sweep metrics such as `scopf.lambda`, `reserves.mcpc.RRS`,
  `bus.congestion[1891]` and `max(bus.lmp)`. `chatlmp schema scopf` prints the options.
- **API:** `POST .../scopf` (blocking), `POST .../scopf/jobs` and `GET|DELETE .../scopf/jobs/current`,
  `GET .../scopf/flows/{contingency}`, and `GET /api/scopf/schema` (docs/api.md).

Results are deterministic: HiGHS runs on one thread, sets are built in index order, and every result carries
`inputs_hash`.

## Validation

`tests/test_scopf.py` and `tests/test_agent_scopf.py` (the kernel's LP), `tests/test_scopf_pypsa.py` (PyPSA's LOPF,
`engine = pypsa`) and the lab (`docs/approximations.md`, ids `scopf_cg`, `scopf_cg_penalty` and `engine_scopf`). Each engine against the
same reference, measured:

| Check | Reference | Kernel's LP | PyPSA's LOPF |
|---|---|---|---|
| base case (no contingencies), Texas2k | the existing DC-OPF | λ and every LMP within 1e-6 (5e-11 measured) | within 1e-6 (λ 4e-11, LMPs 3e-9) |
| rated IEEE 118, complete N-1: plain, islanding included, per-pair slacks, fixed reserves, ASDC with load reference | the brute-force full formulation (`engine/scopf_full.py`, one B-θ network per contingency, every row present) | λ and LMPs within 1e-6; the same objective and total shadow price | the same (LMPs 1.4e-12, objective 3e-15 relative); also the kernel's LP row for row: the same rows, iterations and MCPCs |
| imported list (two-branch, unit trip, branch + unit, an islanding pair) and a `.mon` interface | the same | within 1e-6 | within 1e-6 (3e-13), read from the Network's stored lists |
| every kind of row | the re-factorized post-contingency network | flows within 1e-8 MW | flows within 1e-8 MW, the rows written over the base-case flows (`PostFlows.terms`) |
| Texas2k, full N-1 (2,761 contingencies × 810 monitored at 345 kV), fixed reserves | the full formulation over every contingency the LP used plus every 100th other (171k rows) | λ 6.5e-11, LMPs 6.5e-11 $/MWh; 65 ms against 6.6 s | the same (λ and LMPs 6.5e-11); 0.67 s |
| Texas2k, full N-1 over every rated branch (Att. P, about 60 pairs unenforceable, prices up to $1.3M/MWh) | the same over 190 contingencies (1.5M rows) | LMPs within 4.6e-9 relative, λ 4.4e-7; 0.30 s against 93 s | LMPs 3.4e-9 relative, λ 4.4e-7; 0.90 s |
| rated IEEE 118, its 177 single outages that island nothing; Texas2k, 30 outages (19 rows binding) | PyPSA's own `optimize_security_constrained` over the same outages: every (branch, outage) row, hard limits, linear costs, solved by linopy's HiGHS | — | λ 1e-14 / 8e-13, LMPs 3e-12 / 1.3e-9 $/MWh, the same objective and total shadow price |

PyPSA's own security-constrained LOPF builds every (branch, outage) row; constraint generation adds the few that bind
(19 of 182,000 on the Texas2k list) and reaches the same optimum. Texas2k's full N-1 is not attempted in PyPSA's
form: 2,761 outages × 3,043 branches in both directions is about 17 million rows. Units with identical offers are
tie-broken by case row (`model.costs.offer_curves`: each later row's pieces cost $1e-6/MWh more), so the two engines
return the same dispatch: 0 MW apart on Texas2k at Att. P, where the LP's choice among tied units had left them
25 MW apart (held by `tests/test_scopf_pypsa.py` to 1e-6 MW).

The partial brute force is a full-N-1 check. The CG result is certified over every contingency, so any
formulation between the CG LP and the full one, such as the full formulation over the contingencies the LP used
plus others, has the same optimum. The full formulation over all 2,761 contingencies would have about 10–22 million
rows.

**Where prices are not unique.** These are properties of the LP, not errors, and both formulations return valid
prices:
- Identical rows, such as two series elements carrying the same flow, or two outages with the same effect, can
  split one shadow price between them. The total is the same, but the price at a bus with no load or generation
  between such series elements is not unique. The tests compare LMPs at every bus with load or generation. Which of
  two identical rows carries the dual can also differ between the engines (on Texas2k at 345 kV the kernel binds
  Plano 1 345 – Plano 2 345 #1 after the outage of #2, PyPSA the mirror pair, with the same μ), so compare binding
  sets by their total shadow price, not row by row.
- The same holds when an unenforceable element's shared slack ties several of its contingencies.

## Speed

Measured 2026-10-20 at 05:55 on the development machine, shared with other work at the time (load average
6, 9 and 12 over 1, 5 and 15 minutes), median of three runs on a session whose topology was already prepared; the
kernel's earlier numbers, measured idle, were 0.08-0.4 s, 0.33-0.4 s and 7.5 s.

| Case | Contingencies × monitored | Kernel's LP | PyPSA's LOPF (`engine = pypsa`) |
|---|---|---|---|
| Texas2k, 345 kV monitored, full N-1 | 2,761 × 810 | 0.08 s (2 iterations, 29 rows) | 0.62 s (linopy's build 0.43 s, LP 0.11 s) |
| Texas2k, every rated branch, full N-1, Att. P | 2,761 × 3,043 | 0.32 s (5 iterations, 424 rows) | 0.95 s (build 0.45 s, LP 0.26 s) |

The lab's `engine_scopf` row also times a map click (an outage, then the run), where both engines prepare the new
topology (the kernel its LU and contingency classification, PyPSA also its solve copy): 0.07 s against 0.66 s on
Texas2k (the run of 2026-10-21 15:47), so the kernel is 8.9× faster there. Speed does not set
the default; exactness gates it ([pypsa.md](pypsa.md) "The end state").

On Texas2k at rate A, about 60 pairs cannot be enforced, mostly 345/115 kV transformer outages feeding 115 kV load
pockets. They are reported as such: the public model is not N-1 secure there. Monitoring 345 kV only, or using a uniform violation price, gives a clean study of the bulk system.
