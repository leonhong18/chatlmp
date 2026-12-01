# PyPSA: the case model and the engines

## The end state

*The decision of 2026-10-20: "Our engine solves."* The `pypsa.Network` is Chat LMP's case model, its
file format (on disk and for interchange: PyPSA networks open as cases and every case exports as one) and its
exactness referee (`tests/test_pypsa_exact.py`, `chatlmp pypsa check`). The kernels, Chat LMP's own
NumPy/SciPy/HiGHS engine, solve on the Network's array view: they are the default engine of every operation that has a
choice (`dc`, `ac`, `opf` and `scopf`) and the only engine of the rest (sensitivities, N-1, transfer, hosting and the
time series). PyPSA's solvers stay one setting away (`engine=pypsa`), for comparison and for what the
kernels do not do: unit commitment, storage and multi-period runs. The approximation lab and the exactness suite are
the accuracy gate on the kernels; the lab's 10× speed rule no longer decides which engine solves. New analyses run on
the Network's view with the session's edit log replayed; they are not ported onto PyPSA's solvers.

This section is the one statement of the engines' roles; the README, `AGENTS.md`, [agents.md](agents.md),
[scopf.md](scopf.md) and [approximations.md](approximations.md) point here.

## In three sentences

Every grid case is a `pypsa.Network`, built from the source's arrays by one native builder (never pandapower's
bridge, never PyPSA's pypower or pandapower importers), and a session holds that Network with its edits applied.
`dc`, `ac` and `opf` run by default on Chat LMP's own NumPy/SciPy/HiGHS engine on the Network's array view
(`engine = kernel`), or on PyPSA's `lpf`, `pf` and `optimize` (`engine = pypsa`), with what PyPSA lacks (reactive
limits, soft branch limits, islands, phase shifts in the LOPF) added around them; the two agree to solver tolerance on
every case ("The end state" above). Everything else derives the MATPOWER-layout arrays it has always used from
the Network (the view), so the UI, the CLI and MCP see the same commands, schemas and numbers.

## The case model

`cases.load_network(case_id)` builds a case's Network once per process (`pypsa_model/build.py`); a market case
(`meta["kind"] == "market"`: PTDF form, no topology, which a plug-in can provide) is the one exception and stays an
array case. `Session.net` is the session's Network (the
case's own until an edit to ratings, impedances or interface limits makes a patched copy, `Session.net_version`),
`Session.view` its array view and `Session.case` the view's arrays (`pypsa_model/view.py`), so every consumer of
`Session.case` runs unchanged. The view gives back exactly what the builder took: every built-in case round-trips
to the last bit of the unit conversions (relative 4e-16) with its metadata intact (`tests/test_pypsa_model.py`), and
PyPSA's own admittance matrix equals the kernel's on IEEE 300 and Texas2k.

### Units and conventions

| MATPOWER (system base `base_mva`) | PyPSA 1.2 |
|---|---|
| bus `BASE_KV`, lon/lat, `VMIN`/`VMAX` | `Bus.v_nom` kV, `x`/`y`, `v_mag_pu_min`/`max` |
| line `r`, `x` pu; `b` pu | `Line.r`, `x` ohm = pu × v_nom(bus0)² / base; `b` siemens = pu × base / v_nom(bus0)² |
| transformer `r`, `x`, `b` pu | `Transformer.r`, `x`, `b` per unit on its `s_nom`; `model = "pi"` (PyPSA's default `"t"` is not MATPOWER's) |
| `TAP` (0 = 1), `SHIFT` deg | `tap_ratio` on the from side (`tap_side = 0`), `phase_shift` deg |
| `RATE_A` | `s_nom`; unrated (0) is `s_nom_extendable = True` at zero cost, which `optimize` reads as unlimited; an unrated transformer's impedance base is `base_mva` |
| `BR_STATUS`, `GEN_STATUS` | `active` |
| bus `GS`, `BS` (MW, MVAr at 1 pu) | `ShuntImpedance` `S<bus>`: `g`, `b` siemens |
| bus `PD`, `QD` | `Load` `L<bus>`: `p_set`, `q_set` |
| gen `PMAX`, `PMIN` | `p_nom = |PMAX|` (|PMIN| when PMAX is 0), `p_max_pu = PMAX/p_nom`, `p_min_pu = PMIN/p_nom` (a fixed export is `p_nom = 9`, both −1) |
| gen `PG`, `QG`, `VG` | `p_set`, `q_set`, `gs_vset`; the bus's `v_mag_pu_set` is its first in-service unit's |
| bus type | generator `control`: `Slack` for the first in-service unit at the reference bus, `PV` at PV buses, else `PQ` |
| `QMAX`, `QMIN` | `gs_qmax`, `gs_qmin` |
| gencost polynomial (n = 3) | `marginal_cost` = c1, `gs_c2`, `gs_c0`, `start_up_cost`, `shut_down_cost`; any other row whole in `gs_gencost` (JSON) |
| fuel | `carrier` |

`gs_c2` is not PyPSA's `marginal_cost_quadratic` on purpose: that would make `optimize` a QP, and HiGHS's QP path
reported the bounded Texas2k QP as unbounded (the reason the kernel's OPF is a piecewise-linear LP).

### Names

Element names are the agent's references: buses by external number (`"5001"`), branches `<from>-<to>-<ckt>` in
external numbers (a repeat, a parallel circuit that shares its circuit id, gets `/2`, `/3`), units `<bus>-<machine id>` (the importer's machine id, else the unit's order at its bus), loads `L<bus>`,
shunts `S<bus>`. `gs_row` keeps each element's row in its MATPOWER table, so `branch=1834` and `gen=12` still resolve.

### The `gs_` columns and `n.meta["gs"]`

A PyPSA user can ignore every `gs_` column; Chat LMP needs them to give the case back.

| Component | Columns |
|---|---|
| Bus | `gs_row`, `gs_number` (external number), `gs_name`, `gs_type` (MATPOWER bus type 1-4), `gs_area`, `gs_zone`, `gs_sub` (substation), `gs_vm`, `gs_va` (the case's voltage, the AC starting point), `gs_kv_unknown` |
| Line, Transformer | `gs_row`, `gs_ckt`, `gs_rate_b`, `gs_rate_c`, `gs_angmin`, `gs_angmax`; `gs_tap_one` (a line's MATPOWER tap of 1), `gs_tap_unset` (a transformer's tap of 0), `gs_line` (a line with a tap, solved as a transformer) |
| Generator | `gs_row`, `gs_vset`, `gs_qmax`, `gs_qmin`, `gs_mbase`, `gs_c2`, `gs_c0`, `gs_gencost`, `gs_cost_<model>` (the case's other cost models, one JSON row per unit) |
| any | `gs_mp_<name>`: MATPOWER result and OPF columns beyond the mapped ones (`pf`, `qf`, `mu_sf`, …), kept verbatim |
| any | the case's per-element metadata: `bus_*`, `branch_*` and `gen_*` lists become `gs_*` columns (a case's rating and impedance sources, unit codes, …, where it has them), so they follow their element through any edit |
| imported PyPSA networks | `gs_std_type` (the standard type a line or transformer was resolved from), `gs_turned` (a transformer turned round to put its tap on bus0), `gs_link` (a load that stands for a link's port), `gs_storage` (a unit that was a storage unit); see [import.md](import.md#pypsa-networks) |

`n.meta["gs"]` holds the rest: the case's id, name, base MVA and whether its coordinates are real; area, zone and
substation names; the MATPOWER table widths; which column holds which metadata entry; and the metadata itself as
JSON (arrays carry their dtype and shape). The imported contingency list and monitored set are stored by element
name and decoded to the current rows, so they stay right when rows move. Per-element lists that cannot be columns
(such as a route polyline per branch) are in the case's row order; an edited case's view puts them in its own
rows, matching elements by name (`edits.row_lists`).

### Files and the fingerprint

`pypsa_model.io.save(n, "case.nc")` writes PyPSA's netCDF; metadata entries over 64 KiB of JSON (long contingency
lists, route polylines, a build report) go to `case.gs.json.gz` beside it, named with its SHA-256 in `n.meta["gs"]`, so a
sidecar that does not belong is refused. `io.load` merges it back; any PyPSA user can open the `.nc` alone. The
network fingerprint (`pypsa_model/fingerprint.py`) is the SHA-256 of every component's input columns in a canonical
order plus `n.meta["gs"]`, less the two inputs no solve reads (bus coordinates, which a schematic layout's cache
rounds, and the source path): results and PyPSA's derived columns do not change it, a netCDF round trip keeps it, and
it is the case fingerprint in run hashes and snapshot ids (`base/hashing.case_fingerprint`), so the UI's hand-off
and the agent address the same case.

## The engines

| | `engine = pypsa` | `engine = kernel` |
|---|---|---|
| `dc` | `n.lpf` | B-θ with a cached sparse LU per topology (`engine/dcpf.py`) |
| `ac` | `n.pf` inside the PV→PQ outer loop | Newton-Raphson with a pre-ordered Jacobian LU and PV→PQ switching in-loop (`engine/acpf.py`) |
| `opf` | `n.optimize.create_model()` plus segments and soft limits, solved by HiGHS, the model kept per topology | the same LP assembled directly for HiGHS (`engine/opf.py`), kept per topology (`DCOPFModel`) |
| `scopf` | `n.optimize.create_model()` plus segments, reserves and violation slacks, grown by constraint generation with rows over its flow variables ([scopf.md](scopf.md) "Two engines") | the kernel's LP with rows over the units (`engine/scopf.py`) |
| everything else | the kernels on the view | the kernels on the view |

`dc`, `ac`, `opf` and the SCOPF run on the kernel by default ("The end state" above; "Engine defaults" below). The
settings are
`approx.engine_dc`, `engine_ac`, `engine_opf` and `engine_scopf`, which `chatlmp doctor` reports
(`pypsa.engines`). Pick it per solve with `--engine` (`chatlmp dc --case texas2k --engine pypsa`; the MCP tools
take `engine`), per session in the UI's Lab panel (one engine row per operation) or with
`PUT /api/sessions/{sid}/approximations` (`{"engine_ac": "pypsa"}` for one, `{"engine": "pypsa"}` for all), per
process with `CHATLMP_ENGINE=kernel|pypsa` (all; unset or `lab` means the defaults). An explicit engine always
wins. Each of their results says which ran: `provenance.engine` (`{"name": "kernel", "pypsa": "1.2.4"}`: the engine, and the
PyPSA release the case model is) and `summary.engine`. The test suite runs on the defaults (`tests/conftest.py`): its
numbers, iteration counts and timings are the kernels'; the exactness suite holds PyPSA to them.

### Engine defaults

The kernel solves `dc`, `ac`, `opf` and `scopf` by default ("The end state" above). This supersedes the defaults of
2026-10-19: first PyPSA for `dc`, `ac` and `opf`, then, later that day, the kernel per operation where the lab measured
it exact and at least 10× faster on every case, which kept `opf` on PyPSA because its click measured under 10× on the
largest case the lab then ran; the SCOPF was already on the kernel.

The lab's engine rows (`engine_dc`, `engine_ac`, `engine_opf`, `engine_scopf`; `lab/engine.py`) are now the accuracy
gate on that default: the kernel must be **exact against PyPSA within the exactness suite's tolerances on every case
the lab runs** (IEEE 118, IEEE 300 and Texas2k, Texas2k for the SCOPF, and any case a plug-in's lab rows add,
`Plugin.lab_rows`), on the base case and on three outages that island nothing (islanded topologies are
`tests/test_pypsa_exact.py`'s); for the OPF that covers the LMPs, the dispatch, the objective and the binding and
violated sets, for the SCOPF λ, the LMPs and the objective with both runs certified ([scopf.md](scopf.md)). An
operation whose kernel fails falls back to PyPSA, the referee, until it is fixed, and `tests/test_pypsa_speed.py`
fails on the committed results meanwhile. Speed is measured and reported, not ruled on: the click is a map click (a
click at about 2 s on PyPSA against 0.03 s on the native kernel is the gap that set the default), an outage then the
re-solve, both engines in this process. The
lab's run of 2026-11-12 04:30 (machine load average 3.7 → 4.1 on 16 CPUs, a quiet machine), from
`docs/approximations.md` "Engine defaults":

| Operation | Default | Click on Texas2k: kernel / PyPSA | Click on IEEE 300: kernel / PyPSA | Slowest case | Largest disagreement |
|---|---|---:|---:|---:|---|
| `dc` | **kernel** | 2.8 ms / 188 ms | 0.8 ms / 66 ms | 67× (Texas2k) | 5.4e-11 MW |
| `ac` | **kernel** | 20 ms / 0.99 s | 4.8 ms / 0.29 s | 49× (Texas2k) | 7.9e-14 pu, the same units held |
| `opf` | **kernel** | 58 ms / 0.88 s | 2.9 ms / 0.28 s | 15× (Texas2k) | 7.0e-10 $/MWh, objective 1e-13 relative, the same binding and violated branches |

The SCOPF's rows are in `docs/approximations.md`; [scopf.md](scopf.md) has its own speed table (the run of
2026-10-21 15:47). `CHATLMP_ENGINE=pypsa`, `--engine pypsa`, the MCP tools' `engine` or the Lab panel's
engine rows put any of them on PyPSA; `chatlmp pypsa check` runs both on one target and compares them.

The defaults travel with the tool: `docs/approximations.json` is a link to the solver's packaged
`chatlmp/bundled/approximations.json`, which its wheel ships and `config.approx_results` reads in a checkout and an
install alike, so `uv tool install`, `uvx` and the solver installed alone run the checkout's defaults and run hashes; `chatlmp doctor` names the file it read (`pypsa.lab`).

Three exact rows tune the OPF re-solves:

- **`opf_lp_reuse` is on**: the kernel keeps its LP per switching state (`engine.opf.DCOPFModel`) and writes only the
  segment costs and widths and the balance rows' right-hand side; the LP is the fresh build's entry for entry and the
  answer is identical, 1.07× faster on Texas2k (HiGHS's solve, not the LP's assembly, is the kernel's OPF time). An exact row is on while it is faster on every case the lab runs, so a quiet run that finds
  it slower on one turns it off.
- **`pypsa_opf_reuse` is on**: re-solving PyPSA's kept LOPF gives the fresh build's LP entry for entry and its answer
  exactly, 2.5× faster on Texas2k.
- **`pypsa_warm_start` is on**: starting HiGHS from the last basis is 1.9× faster on Texas2k and gives the cold solve's
  LMPs (2e-10 $/MWh) and dispatch (1e-9 MW). It was off while units with identical offers made the optimum's dispatch
  non-unique; the offers are now tie-broken by case row
  (`model.costs.offer_curves`), so the optimum is unique. The kernel's kept LP re-solves cold.

### How the PyPSA path solves

`pypsa_model/solve.PypsaEngine` prepares a solve copy of the session's Network per network version and switching
state, as the kernels cache an LU per topology (a session keeps the last four on cases under 5,000 buses, so an
outage click and its undo reuse them, and one above): dead islands are removed (a `Bus` has no `active` in PyPSA 1.2,
and an island without generation or load would make `optimize` infeasible), in-service flags set, each unit's
`control` taken from the kernel's bus types (one `Slack` per live island at the kernel's reference), a load put at
every live bus. PyPSA's sub-networks (`topology.determine_topology`: `determine_network_topology` from a sparse
adjacency and without the cycles, which `lpf` and `pf` never read) and `calculate_dependent_values` run once on it;
the bus order and the B and Y matrices are recomputed by PyPSA's sub-network methods when the controls change; each
solve writes the working state's injections (one column assignment per attribute) and calls PyPSA with `skip_pre`.

- **dc**: `n.lpf`, results in `lines_t.p0` and `buses_t.v_ang`.
- **ac**: PyPSA's generators have no reactive limits, so `n.pf` runs inside the kernel's outer loop: units over a
  limit switch to `control = "PQ"` at that limit, a bus whose units are all held goes PQ, a bus held at a limit
  whose voltage crosses its setpoint is released (back-off), and `n.pf` re-runs from the last solution. The
  switched set is the kernel's. PyPSA's Newton has no line search, so a stressed case the kernel's damped Newton
  converges can diverge here.
- **opf**: PyPSA's LOPF (nodal balance and Kirchhoff cycle constraints) with the kernel's formulation added as
  linopy terms: each unit's cost as 4 segments between Pmin and Pmax, and soft branch limits with violation
  slacks at 5,000 $/MWh on rated branches. The model is built once per solve copy (`solve.Lopf`; the KVL rows by
  `topology.kirchhoff`, below) and its matrices (`m.matrices`) go once into a HiGHS instance it keeps. An OPF on the
  same copy changes numbers only (the units' bounds, segment widths and slopes, Pmin, the loads), so a re-solve
  writes those into HiGHS and re-runs it, from the last basis (`pypsa_warm_start`, "Engine defaults" above); the LP
  it holds is entry for entry the one a fresh build makes
  (`tests/test_pypsa_speed.py`). The result goes back through linopy's `assign_result`; PyPSA's
  `assign_solution` and `assign_duals` then write `generators_t.p`, `lines_t.p0`, `buses_t.marginal_price` and
  `mu_upper`/`mu_lower`. Two lab rows hold this to a fresh build (`pypsa_opf_reuse`, on) and the warm start to a cold
  solve (`pypsa_warm_start`, on), each a session setting of the same name.
- **Large OPFs in a short-lived process, opt-in** (`pypsa_model/isolate.py`): with `CHATLMP_PYPSA_ISOLATE=always`
  (every PyPSA OPF) or `auto` (cases of 5,000 buses or more) a PyPSA OPF runs in a child process that exits after the
  solve and sends back the result and the optimisation copy (the `last_network`), so the memory the solve took is
  returned. Children fork from a server that has imported PyPSA (no import per solve) and builds no Network. A child
  that dies is survived: its pool is replaced and the solve retried once (`isolate_retry` in the timings), and a
  second death is an error rather than a crashing solve inside the server. Where no process can start (an agent's
  sandbox) the solve runs in-process and its timings say so (`isolated: false`). The default is `never` (since
  2026-10-20): isolation now costs more than it returns ("Speed and memory").

Angles carry the kernels' convention (the case's angle at each island's reference; PyPSA puts its slack at 0).
`pypsa_model.solve.results_to_frames` writes a kernel result into the same frames, and the session keeps the last
PyPSA solve network (`Session.last_network`) with its result in place.

### What PyPSA 1.2.4 lacks, and how the solve copy supplies it

| PyPSA 1.2.4 | Effect | Here |
|---|---|---|
| no generator reactive limits | `pf` cannot enforce Q limits | the outer loop over `gs_qmin`/`gs_qmax` |
| `s_nom` is a hard limit; no load shedding | the base OPF of a case with an overload no dispatch removes is infeasible | violation slacks at the penalty on rated branches |
| a `Bus` has no `active` | dead islands stay in the model | removed from the solve copy, reported as `dead_buses` |
| the LOPF writes Kirchhoff cycles as Σ x·s = 0 | phase shifters are ignored by `optimize` (its `lpf` honours them) | the cycle rows get −Σ C·φ on the right-hand side |
| the LOPF's cycles run through out-of-service branches, whose flow is left out of the row | a meshed network with an open branch is over-constrained (infeasible or wrong) | out-of-service branches leave the optimisation copy |
| shunt conductance is not in the LOPF's nodal balance | the OPF serves less load than the DC models (`lpf`, the kernel) count | the optimisation copy adds it to the bus's load at 1 pu |
| a unit with `p_set` is fixed in `optimize` | the case's dispatch would be frozen | `p_set` is cleared in the optimisation copy |
| a unit with `p_nom_extendable` (or `committable`) is sized (or committed) by `optimize` | an imported PyPSA network's units would be capacity expansion, not a dispatch | the optimisation copy turns both off: each unit between Pmin and Pmax, as in the kernel's OPF |
| `optimize`'s post-processing inverts a dense B per sub-network for the angles | dense in the bus count: minutes on a large case | skipped; the angles come from `lpf` on the dispatch |
| linopy's HiGHS interface prints HiGHS's banner on stdout | breaks the agent's JSON output | the kernel's HiGHS driver solves `m.matrices` |
| `determine_network_topology` builds a dense bus × bus adjacency frame and runs `find_cycles` on every sub-network (a `dok_matrix` filled one entry at a time) | memory that grows with the square of the bus count; 1.7 s of every Texas2k solve copy, for cycles `lpf` and `pf` never read | `topology.determine_topology`: the same sub-networks and bus controls from a sparse adjacency, no cycles |
| the LOPF's KVL step calls `cycle_matrix()`, which runs the topology again and densifies the cycle matrix (branches × cycles floats, and copies of it) | on a large case, most of the memory a process holds after one PyPSA OPF | `topology.kirchhoff`: PyPSA's cycle basis (networkx's `cycle_basis` on the same graph, then the parallel-branch cycles) built sparsely, the same rows; `pypsa()` routes the KVL step there for solve copies only |
| `SubNetwork.graph` adds edges component by component in the iteration order of a Python `set` | PyPSA's cycle basis, so its exact LP rows, can change between processes (`PYTHONHASHSEED`); the optimum is the same to solver tolerance | the replica follows the same set, so in-process it matches PyPSA entry for entry |
| every `Network` sets a CRS through pyproj, which opens PROJ's `proj.db`; PROJ then closes its cached SQLite handles in every forked child | on macOS that close can log through `os_log`, which crashes the child before it execs: agent job runners and pool workers died silently (SIGSEGV) once their parent had built a Network | `pypsa_model.pypsa()` registers PROJ's own `proj_cleanup` as a `pthread_atfork` prepare handler, emptying the cache in the parent before each fork; `chatlmp doctor` reports it (`pypsa.fork_guard`) beside each operation's default engine, and the loader logs once if it cannot install |

## Agreement and speed

The exactness suite (`tests/test_pypsa_exact.py`, the migration's gate) compares the engines on the same Network:

| Case | `dc` max ΔP (MW) | `ac` max Δ|V| limits off / on (pu), units held | `opf` max ΔLMP ($/MWh), binding |
|---|---:|---:|---:|
| IEEE 118 (rated for the OPF) | 1.2e-12 | 8.9e-16 / 8.9e-16, 6 | 2.0e-12, 0 |
| IEEE 300 | 9.0e-12 | 2.0e-14 / 3.6e-14, 10 | 1.7e-12, 0 |
| Texas2k (windy 80% for the OPF's congestion) | 3.5e-11 | 1.4e-14 / 8.7e-15, 65 | 7.3e-11 (3.8e-11), 1 (6) |
| `t_psse_case3.raw` (upload: taps, two phase shifters, 3-winding transformers, a dead island) | 1.2e-10 | 2.1e-14 / 1.1e-14, 6 | 2.7e-10, 6; the same 589 MW of violations |

Tolerances: 1e-6 MW and 1e-6° for `dc`; 1e-8 pu and rad with an identical switched set for `ac`; 1e-6 $/MWh at
buses with load or generation, 1e-3 MW of dispatch and identical binding and violated sets for `opf`. Objectives
agree too but are not gated (constants and segment integration are each engine's own).

Beside the cases above, the suite holds what no built-in case exercises, at the same tolerances:

- a rated IEEE 118 with three phase shifters (5°, −3°, 10°), an off-nominal tap and 12 MW of shunt conductance, in
  every `dc`, `ac` and `opf` comparison; the LOPF's flows at its optimum equal a DC power flow of that dispatch;
- unrated branches are unmonitored in both engines (IEEE 118's OPF: nothing binds, every price is λ);
- PyPSA's branch duals, `mu_upper` ≤ 0 ≤ `mu_lower` (written only by `assign_duals(assign_all_duals=True)`), give the
  kernel's signed shadow price as μ·dir = −(mu_upper + mu_lower);
- every live island's reference is its largest unit, and is PyPSA's `Slack` unit; an island with generation and no
  load is dead in both; a dead island's branches carry nothing and units that are off give no reactive power;
- angles keep the case's reference (IEEE 118's slack at 30°);
- transformers are pi models (with charging on IEEE 118's transformers PyPSA's default T model moves the solution);
  an unrated transformer's impedance is on the system base, finite;
- two units at one bus share its reactive power by their Q ranges.

### Speed and memory

`uv run python -m chatlmp.lab.engine_bench` measures what a solve, an edit and a map click cost on each engine, and
the memory a process keeps; every (case, operation, engine) runs in a fresh process. *First solve* is a new session's
first (a PyPSA solve copy is prepared there, and for the OPF its LOPF built), *re-solve* the same solve again (for the
OPF, after a load change), *outage click* an outage then the re-solve (a new topology), *API click* the same through
`POST /api/sessions/{sid}/edit` with the payload, which is the map's round trip less the browser. *Peak* is the
process's high-water mark, *kept* its resident memory once the session is dropped. Before is the PyPSA path
before the changes listed below the table, after is the current one; both ran on a busy machine, so the absolute times
are high and the ratios are the signal.

The PyPSA path, before → after:

| Case | Solve | First solve | Re-solve | Outage click | API click | Peak memory | Kept after the session |
|---|---|---:|---:|---:|---:|---:|---:|
| Texas2k | `dc` | 788 ms → 255 ms | 168 ms → 207 ms | 788 ms → 379 ms | 832 ms → 648 ms | 415 MB → 340 MB | 388 MB → 340 MB |
| Texas2k | `ac` | 1.7 s → 1.7 s | 1.2 s → 1.6 s | 2.0 s → 1.9 s | 2.0 s → 1.3 s | 425 MB → 325 MB | 397 MB → 319 MB |
| Texas2k | `opf` | 2.7 s → 1.2 s | 1.9 s → 374 ms | 2.4 s → 1.2 s | — | 688 MB → 476 MB | 671 MB → 478 MB |

An isolated OPF's own peak is the child's (about the in-process figure) and is returned when it exits; the parent
keeps about what the kernels keep, **but the process also keeps the fork server** its children start from, for the
rest of its life: about 255-270 MB resident (PyPSA, linopy, xarray and the solve path imported) plus a 17-19 MB
resource tracker. Now that the sparse topology and KVL keep the in-process peak low, that server takes back most of
what isolation returns. Its costs: the network goes to the child pickled and the optimisation copy comes back
pickled; the first isolated solve also starts the fork server (1.6 s against 0.4 s for the next on IEEE 118; the
UI's first isolated OPF pays it); and every re-solve builds the LOPF afresh in a new child, where an in-process
session re-solves the LOPF it kept. So isolation is opt-in (`CHATLMP_PYPSA_ISOLATE=never` by default; `always` or `auto` for a
memory-tight long-lived process), and `chatlmp doctor` shows the mode (`pypsa.isolate`).

What moved them: the solve copy no longer runs PyPSA's dense topology and `find_cycles` (`topology.determine_topology`;
a Texas2k outage click on PyPSA's `lpf` drops from 788 ms to 379 ms); the LOPF is built with sparse cycles
(`topology.kirchhoff`, half the build time) once per solve copy and re-solved in place (`solve.Lopf`: a Texas2k
re-solve from 1.9 s to 374 ms); and Texas2k's PyPSA OPF peaks at 476 MB instead of 688 MB. The rest of PyPSA's time
is its own: `lpf` and `pf` write their inputs and results
through pandas `.loc` frame assignments, one column per element, which no wrapper can avoid (Texas2k's AC is still
about a second on PyPSA).

The default path after (the kernel for all three, "Engine defaults" above):

| Case | Solve | Default engine | First solve | Re-solve | Outage click | API click | Peak memory |
|---|---|---|---:|---:|---:|---:|---:|
| Texas2k | `dc` | kernel | 4.5 ms | 0.1 ms | 3.1 ms | 28-95 ms | 312 MB |
| Texas2k | `ac` | kernel | 34 ms | 22 ms | 25 ms | 105 ms | 319 MB |
| Texas2k | `opf` | kernel | 66 ms | 57 ms | 63 ms | — | 360 MB |

(The Texas2k DC API click is 28 ms with `engine` set to the kernel and 95 ms on the default path in the same run: the
same solve, so the spread is the machine's load. On `--engine pypsa`, in-process, the OPF rows measured 2.1 s,
0.68 s and 1.6 s at 544 MB on Texas2k, at a load average of about 24.)

A map click on Texas2k (an outage, then the DC re-solve) is the API round trip above; the e2e smoke test measures it
in the browser and holds it under 1 s on the default path and under 3 s with PyPSA forced (`tests/e2e`).

Memory rules: a session keeps four PyPSA solve copies on a case under 5,000 buses and one above, and the last solve's
network goes with its copy; with `CHATLMP_PYPSA_ISOLATE=auto` PyPSA OPFs on larger cases run in a short-lived
process (`isolate.py`), so the parent
stays near the kernels' footprint and the child's memory is returned when it exits; and **sweeps and tune solve on the kernels** unless a scenario sets `engine: pypsa`
(`agent/scenario.run_scenario`), because their pool runs up to ten workers side by side.

### Security-constrained OPF

The kernels' SCOPF (`engine/scopf.py`, [scopf.md](scopf.md)) is constraint generation: solve the base LP, add the
OTDF rows of the (element, contingency) pairs the solution violates, re-solve with the basis kept, until nothing
outside the LP is violated (`certified`). PyPSA's `optimize_security_constrained` writes every (branch, outage) row
up front: on Texas2k's full N-1 that is 2,761 × 3,043 rows per snapshot, so it is not used. Both solve the same
problem, so they should reach the same optimum on the same outage set where PyPSA's form is buildable; measuring
that is a planned comparison row, not established here. PyPSA's own LOPF grown by
constraint generation is the SCOPF's `engine=pypsa` ([scopf.md](scopf.md) "Two engines"); the kernel solves it by
default ("The end state" above).

## What each cannot do

- **PyPSA** (as used here): reactive limits, soft limits, load shedding, islands and references, imported
  contingency and monitored sets (`.con`, `.mon`) all come from Chat LMP's side, and so do the SCOPF's
  constraint generation, AS co-optimisation and Att. P penalties (on PyPSA's model, [scopf.md](scopf.md));
  multi-element OTDF, FCITC and hosting are the kernels', on the view.
- **The kernels**: unit commitment, storage state of charge, multi-period, capacity expansion and clustering, which
  are reachable through `n.optimize` on the case's Network ("Using the Network directly" below).

## Using the Network directly

```python
from chatlmp.cases import load_network
from chatlmp.pypsa_model import io

n = load_network("texas2k").copy()  # the shared Network is read-only
n.lpf()                             # PyPSA's own linear power flow on the case
io.save(n, "/tmp/texas2k.nc")       # netCDF (+ sidecar when needed); io.load reads it back
```

Two PyPSA 1.2 behaviours to know before `n.optimize()`: a unit's `p_set` (the case's dispatch) fixes it, so set
`n.generators.p_set = float("nan")` to dispatch freely, and see the table above for phase shifts and open branches.

## `chatlmp pypsa check`

Any agent can ask "do the two engines agree here": `pypsa check` solves one target (a case, a snapshot, edits) with
the kernels and with PyPSA on the same session, so the same Network and working state, and compares them the way
the exactness suite does, at its tolerances (`agent/commands/pypsa.py`; MCP tool `pypsa_check`).

```
uv run chatlmp pypsa check --case texas2k                          # dc (the default)
uv run chatlmp pypsa check --case texas2k --command opf --edit "renewables fraction=0.8"
uv run chatlmp pypsa check --case upload-<id> --command ac --repeats 3 --no-cache
```

| `--command` | compared | tolerance |
|---|---|---|
| `dc` | branch MW, live bus angles, dispatch | 1e-6 MW, 1e-6°, 1e-6 MW |
| `ac` (`--no-enforce-q-limits` turns the limits off) | live \|V\| and θ; the units held at a reactive limit | 1e-8 pu, 1e-8 rad; identical |
| `opf` | LMPs at live buses with load or generation, dispatch, signed shadow prices, the objective; binding and violated sets | 1e-6 $/MWh, 1e-3 MW, 1e-6, 1e-9 relative; identical |

A number one engine returns where the other returns NaN (a dual not extracted, a missing flow) is a disagreement:
the metric is not ok and `nonfinite` counts those elements (the JSON never carries NaN). A NaN on both sides at the
same element (a dead bus's price) is not compared.

An OPF whose optimum is not unique can be dispatched differently by the two engines: SciGrid-DE's wind units tie
at the same cost, and the engines split them 251 MW apart at the same objective (to 2e-14), LMPs (1e-11) and binding
set. Both dispatches are then optimal, so the dispatch row is `ok` with `degenerate: true` and a note, not a
disagreement.

The answer: `agree` (every metric within tolerance and every set identical), `agreement` (per metric the largest
difference, its unit, the tolerance and the element where it is largest), `sets`, each engine's summary and any
error (an engine that diverges or finds the OPF infeasible is reported there and `agree` is false; when both fail
there is nothing to compare and the command exits 5, `solve_failed`, with both messages), `timings` (wall-clock ms per engine: the first solve, which pays the kernel's factorisation or PyPSA's
solve copy when the session has none, and the median of `--repeats`, plus PyPSA over kernel), and `worst`, the
elements where the engines differ most with both values. `--full` adds every bus, branch and unit with both
engines' values. Like every solve it is cached by run hash, so a cached answer carries the times of the run that
made it; `--no-cache` measures again. On Texas2k: DC agrees to 3.5e-11 MW, AC to 8.7e-15 pu with the same 65 units
held, the OPF to 3.7e-11 $/MWh with the same binding set, PyPSA taking 30-140× the kernels' time.

## Import and export

**Export.** `chatlmp cases export <target> --to pypsa --path case.nc` writes the session's Network with its edits
and operating point applied as PyPSA's netCDF (`pypsa_model/export.session_network`, then `pypsa_model.io.save`):

| working state | in the file |
|---|---|
| branch status | `Line.active`, `Transformer.active` |
| unit status, dispatch, voltage setpoint, Pmax (renewables, edits) | `Generator.active`, `p_set`, `gs_vset`, `p_max_pu`; each bus's `v_mag_pu_set` from its first in-service unit |
| load scaling (area, zone, bus) | every load's `p_set` and `q_set` times its bus's factor |
| transfer injections | loads `T<bus>` at −MW |
| the cost model | the network's own cost columns; the others stay in their `gs_cost_<model>` columns |
| ratings, impedances, interface limits | already in the session's Network |
| added or removed elements | per-element metadata lists in the edited network's row order |

The `gs_` columns and `n.meta["gs"]` are included, the large metadata in a `.gs.json.gz` sidecar beside it when the
case has any, and `io.save` stamps the file with its network fingerprint. Any PyPSA user
opens the `.nc` with `pypsa.Network("case.nc")` and can ignore the `gs_` columns; `pypsa_model.io.load` merges the
sidecar back. Opened again in Chat LMP, the file gives the session's case and solves to its numbers
(`test_cases_export_to_pypsa_round_trip`: an outage, a unit off, a dispatch change, scaled load, a transfer and the
other cost model).

**Import.** "Open case…" and `chatlmp cases import <files>` take a PyPSA netCDF (with its sidecar) or a CSV
folder's files (or a zip of the folder), as an upload (`importers/pypsa_net.py`, [import.md](import.md#pypsa-networks)).
An unchanged export (its stamp matches, one snapshot, no time series, only components Chat LMP reads) opens
exactly as written: the round trip export → import gives equal frames, bit for bit, for IEEE 118, Texas2k,
RAW uploads and edited sessions (`tests/test_pypsa_io.py`). An export changed in PyPSA since (a link
or storage unit added, `s_max_pu` set, time series, new buses or lines) keeps its `gs_` columns and metadata but goes
through the importer's conversions, which fill in what new elements lack and report what they change, so the
kernels and PyPSA solve the same network. Any other network is converted the same way (the first snapshot; links as
fixed injections; storage units as units; non-AC buses, stores and global constraints skipped; standard types
resolved; parallel branches numbered as circuits; …) and the import report lists every approximation. PyPSA's own
`ac-dc-meshed` example opens that way and both engines agree on it.

Only netCDF (a `.nc` with netCDF's signature, read with `import_from_netcdf` whatever PyPSA's suffix dispatch would
pick) and CSV folders are read: PyPSA's HDF5 and Excel files are refused before any reader sees them. A netCDF's
declared sizes (5 million rows along any dimension, 4 GB of data), a sidecar's inflated size (64 MB) and a CSV folder's bytes (1 GB) are capped. Every process that loads an upload (the API, the CLI,
each N-1 pool worker) reads one folder built once and atomically, never one another process is rebuilding.

**Scope.** Single-period networks: multi-period optimisation, investment periods, `n.statistics` and PyPSA-USA's
workflow (it needs an EIA API key) are not part of it, and PyPSA stays pinned below 1.3. Licences: PyPSA's code is MIT,
its example networks CC-BY-4.0 (two are test fixtures, attributed in [data.md](data.md)); PyPSA-USA's code is MIT with no data
licence of its own; Breakthrough Energy's U.S. test system is CC-BY-4.0 and TAMU's synthetic grids are "free for
commercial or non-commercial use" with citation. No file that needs a key, a login or a form is fetched.

### Only the PyPSA layer imports PyPSA

`pypsa_model/`, `importers/pypsa_net.py` and `agent/commands/pypsa.py` are the only modules that import `pypsa` (or
its lazy accessor `pypsa_model.pypsa`); every other module goes through them, so PyPSA's API is in one place and
the discovery paths never pay its import. `tests/test_pypsa_io.py::test_only_the_pypsa_layer_imports_pypsa` holds
it.
