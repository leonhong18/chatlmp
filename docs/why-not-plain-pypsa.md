# Chat LMP or plain PyPSA?

*Part of the [Chat LMP documentation](index.md).*

> **Engine:** Chat LMP's own kernels solve every operation by default, on the case's PyPSA Network; PyPSA's
> solvers are one setting away ([pypsa.md](pypsa.md#the-end-state)). The engine timings below come from the
> approximation lab ([approximations.md](approximations.md)) and the pages named beside them, and move when they are
> re-run.

Every Chat LMP grid case is a `pypsa.Network`, so nothing PyPSA does is lost: `load_network("texas2k")` hands you
the case, and `n.optimize()` runs on it. What Chat LMP adds is the transmission and market work that PyPSA
1.2.4 does not do, or does not do at scale. It also adds the parts a study needs around the solver: engineering model
imports, an agent interface and a UI. For `dc`, `ac`, `opf` and `scopf`, which both can run, its own kernels give the
same answers to solver tolerance, faster (a map click 15 to 124 times on the public cases, a full-N-1 SCOPF 3 to 8
times on Texas2k, in the lab's last run), and they solve by default; PyPSA's solvers stay one setting away (`--engine pypsa`) for comparison.

## What PyPSA alone gives you, and what Chat LMP adds

| Capability | PyPSA 1.2.4 alone | Chat LMP | Measured |
|---|---|---|---|
| AC with generator reactive limits | `pf` has no Q limits (generators carry `q_set` only) | PV→PQ switching with back-off, on either engine | Texas2k against PowerWorld's stored solution: max ΔV 1.5e-4 pu, measured on 2026-12-01 (the test holds it to 5e-4 pu; the README's "How accurate is it?") |
| A base case that is already overloaded | `s_nom` is a hard limit; `add_load_shedding` sheds load at buses instead of pricing the overload | soft branch limits with violation slacks at a penalty price, as ERCOT's Att. P prices what it cannot enforce | PSS/E's sample case (`t_psse_case3.raw`, opened as an upload) solves with the same 589 MW of violations on both engines |
| Islands, phase shifters, open branches | a `Bus` has no `active`, so a dead island makes `optimize` infeasible; the LOPF ignores phase shifts and runs its cycles through open branches | each one fixed in the solve copy ([the full list](pypsa.md#what-pypsa-124-lacks-and-how-the-solve-copy-supplies-it)) | an upload with taps, two phase shifters, 3-winding transformers and a dead island: the engines agree to 1.2e-10 MW |
| Shift factors at scale | `calculate_PTDF` is dense: branches × buses, 3,043 × 2,007 on Texas2k (49 MB), and a dense LODF is branches × branches (74 MB); both grow with the square of the case's size | a sparse LU per topology; LODF and multi-element OTDF from it (Woodbury) | LODF within 5e-14 of rating against re-factorizing, 86× faster than re-solving, on Texas2k |
| Full AC N-1 | `lpf_contingency` gives DC flows per outage; AC is a loop of `pf` you write | a DC screen, then Newton on every outage across a worker pool, worst first, cancellable | Texas2k's 3,043 outages in 4.5 s on 10 workers (measured under load) |
| Security-constrained dispatch | `optimize_security_constrained` writes a row for every (branch, outage) pair at once: 2,761 × 3,043 pairs in both directions, about 17 million rows, per hour on Texas2k | constraint generation over exact OTDF rows, certified when nothing outside the LP is violated, with ERCOT's five AS products co-optimised | Texas2k's full N-1 over every rated branch in 0.3 s; at 345 kV within 7e-11 $/MWh of the full formulation ([scopf.md](scopf.md)) |
| Transfer capability and hosting | none | FCITC with N-1 and a hosting heatmap at every bus, both exact | hosting at Texas2k's 1,725 sites at 115 kV and up in 1.4 s; FCITC within 1e-6 MW of brute force ([hosting.md](hosting.md)) |
| An hourly day | `n.snapshots` makes one multi-period LP; with security constraints that is the row count above, 24 times | one SCOPF per hour on that hour's topology and inputs, warm-started exactly | a Texas2k day of 24 N-1 SCOPFs in under a second, warm and serial ([timeseries.md](timeseries.md)) |
| Engineering models in | netCDF, CSV, HDF5, Excel; PYPOWER and pandapower networks | also PSS/E RAW 29-35 with `.con`, `.mon` and `.sub`, CIM/CGMES and PowerWorld AUX; any case goes back out as a PyPSA netCDF (`cases export --to pypsa`) ([import.md](import.md)) | the RAW importer round-trips Texas2k at full precision; a netCDF round trip gives equal frames, bit for bit, on the cases tested: IEEE 118, Texas2k, two RAW uploads and an edited session ([import.md](import.md)) |
| Memory at scale | `determine_network_topology` builds a dense bus × bus adjacency even for a power flow; the LOPF densifies a branches × cycles matrix | sparse topology and cycles on the PyPSA path; the kernels by default | one PyPSA OPF on Texas2k peaks at 688 MB with PyPSA's own topology and cycles, 476 MB with the sparse ones; the kernel's OPF at 360 MB ([pypsa.md](pypsa.md#speed-and-memory)) |
| Speed of the shared solves | `lpf`, `pf`, `optimize` | the same answers from the kernels, which solve by default | an outage click on Texas2k: `dc` 3.0 ms against 217 ms, `ac` 20 ms against 1.1 s, `opf` 58 ms against 0.89 s ([approximations.md](approximations.md#engine-defaults)); a full-N-1 SCOPF 0.33 s against 0.92 s on Texas2k |
| Use from an agent | a Python API | one registry behind the CLI and MCP: JSON Schemas, exit codes, snapshots, jobs, sweeps and a cache keyed by run hash ([agents.md](agents.md)) | the reference pages are generated from that registry ([reference](reference/index.md)) |
| Use by a person | plotting helpers | the map, a tool per study, an inspector that explains each element and its sources ([the guide](guide/tools/index.md)) | |

Texas2k has 2,007 buses and 3,043 branches; the dense matrix sizes are those counts times 8 bytes. The timings come
from the approximation lab's run of 2026-11-30 ([approximations.md](approximations.md)), which was measured under
load, and from the pages linked in each row, on one 16-core machine (the ratios hold better than the absolute times).

## When plain PyPSA is the better tool

Use PyPSA directly for unit commitment, storage state of charge, multi-period and capacity-expansion studies, and
network clustering. Chat LMP does none of these itself. Its case is a Network, so they all run on it, in the same
process or on a netCDF that `chatlmp cases export --to pypsa` writes (edits and operating point included):

```python
from chatlmp.cases import load_network

n = load_network("texas2k").copy()     # the shared Network is read-only
n.generators.p_set = float("nan")      # the case's dispatch would otherwise fix every unit in optimize
n.optimize(solver_name="highs")
```

The two PyPSA behaviours to know first (phase shifts and open branches in the LOPF) are in
[pypsa.md](pypsa.md#what-pypsa-124-lacks-and-how-the-solve-copy-supplies-it).

## See also

- [PyPSA: the case model and the engines](pypsa.md): the builder, the `gs_` columns, how the engines agree
- [The approximation lab](approximations.md): every shortcut and engine choice, measured
- [Architecture](architecture.md#the-engines): where each engine sits
- [FAQ](guide/faq.md#how-does-it-compare-to-powerworld-psse-pypsa-or-dayzer): the other tools
