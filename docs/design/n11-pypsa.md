# N-1-1 on PyPSA: design note

> **Superseded as a plan:** the end state of 2026-10-20 keeps `n11` on the kernels, on the Network's array
> view with the edit log replayed; it is not ported onto PyPSA's solvers ([../pypsa.md](../pypsa.md) "The end
> state"). This note (`packages/solver/src/chatlmp/engine/n11.py`, 2026-10-19) stays as the record of
> what PyPSA lacks for the study and of the oracle that checks the view against PyPSA.

## Where it runs now

Since stage 1 of the migration, a session's case model is a `pypsa.Network` and
`Session.case` is its array view. `n11` runs on the kernels on that view, whatever the `engine` setting, as N-1,
sensitivities, SCOPF, transfer and hosting do. That holds for both its DC screen (the session's `DCSolver`, the
view's LU) and its AC confirmation (`ac_power_flow`, warm-started per first outage). The rank-2 update belongs with
the sensitivity service, which lives on the view in the target architecture. So
`n11` moves when that service is re-pointed, and this note is the plan for that move.

## What the study computes

The study is engine-independent:

1. **First outages.** The DC N-1 screen ranks every single-branch outage, and the worst K (default 25) become first
   outages.
2. **Second outages.** Every in-service branch is screened as a second outage after each first outage, in DC.
3. **No re-dispatch in between.** Nothing changes between the two outages, so a pair's network is the same in either
   order. The first outage only sets the reference state.
4. **What counts against a pair.**
   - **new:** branches over their rating after the pair that were within it after the first outage alone.
   - **worsened:** branches over in both states that rose by more than 1 point.
   - **added:** Σ(L − 100) over new branches plus Σ(L − L₁) over worsened ones. Pairs rank by `added`.
   - **islanding:** pairs that cut off buses neither outage cuts off alone. These rank next, by load lost.
5. **AC confirmation.** The top M pairs (default 50) are re-solved in AC as an N-1 of their first outage's own AC
   state.

## The narrow interface the algorithm needs

The pure-NumPy parts take arrays, not a network, and port unchanged:

- `rank2_flows` (the Woodbury 2×2 closed form)
- `score`
- `rank`
- `violating`

`tests/test_n11.py::test_rank2_on_pypsa_matrices_matches_pypsa` already drives `rank2_flows` with the case
Network's own matrices: `calculate_B_H` on the session's PyPSA solve copy (`Session.pypsa_engine()`). It agrees with
PyPSA's `lpf` on the post-pair network to 3e-14 of rating, and with the kernel to 4e-14 (Texas2k, 10 pairs).

The rest of `screen()` needs this from each sub-network (island):

| Needs | Native today | On a `pypsa.Network` |
|---|---|---|
| Bus order with the slack, branch order | `Topology`, `DCSolver.nonref` | `SubNetwork.buses_o` (slack first), `SubNetwork.branches_i()` |
| Reduced Laplacian B, branch-flow matrix H, incidence K (sparse) | `DCSolver.mat` (Bbus, Bf) | `SubNetwork.calculate_B_H()` → `.B`, `.H`, `.K` (taps folded into `x_pu_eff`, phase shifts as injections) |
| A sparse LU of B without the slack, solved for blocks of columns | `DCSolver.lu` + `lu_solve_columns` | `scipy.sparse.linalg.splu(sub.B[1:, 1:])`. This one is ours: PyPSA has no sparse factor API. |
| Base real flow per branch | AC `sf.real` or DC `pf` | `lines_t.p0` / `transformers_t.p0` after `pf()` or `lpf()` |
| Ratings and the monitored set | `RATE_A`, `.mon` | `s_nom`; the monitored mask stays ours |
| Load per bus and generator buses, to de-energize an island | `pd`, `gen_bus` | `loads.p_set` by bus, `generators.bus` |
| AC solve of one branch-status vector, warm-started from a given state with its Q-limited set | `ac_power_flow(V0=, q_start=)` | `pf(use_seed=True)` after writing the seed into `buses_t.v_mag_pu`/`v_ang`; Q limits missing (below) |

To port, I suggest replacing the `DCSolver` argument of `screen()` with a small adapter that has four parts:

- `phi(branches)`: Φ columns, H·B⁻¹·K[:, k].
- `bus_response(buses)`: H·B⁻¹·e_m, for the island path.
- `post_outage(f, ks)`: the N-1 screen's island rule.
- `refactor(branch_on)`: a factor for a changed branch set.

The adapter can be built from either engine. The rest of the screen stays as it is.

## What PyPSA lacks for N-1-1, measured on Texas2k (PyPSA 1.2.4)

1. **No scalable sensitivities.** `calculate_PTDF` inverts B densely (`spsolve` against an identity), and
   `calculate_BODF` builds a dense branch × branch matrix.
   - **Texas2k:** 3,043² is fine (74 MB).
   - **Larger cases:** the matrix grows with the square of the branch count, on top of a dense inverse.
   - **Keep:** the blocked columns from a sparse LU of `SubNetwork.B`, which is what the screen does now. Texas2k
     screens 76,050 pairs in 0.8 s that way ([../n11.md](../n11.md) "Speed").
2. **No multi-outage contingency.** `lpf_contingency` takes single-branch outages only, through the dense BODF.
   Nothing does N-1-1 or N-2.
3. **No islanding rule.** BODF divides by 1 − PTDF_kk, so a bridge gives inf or NaN; PyPSA hides the warning with
   `errstate`. There is no rule that de-energizes the island and lets the reference take up its net injection.
   Keep two pieces of ours:
   - **The `_Radial` path:** a pair that cuts off a second outage's own N-1 island, solved by the post-outage
     PTDF of the island's boundary bus.
   - **The re-factorization fallback:** for new islands and radial first outages.
4. **Per-pair solves are a reference, never the screen.** One pair costs about 0.7-1.5 s in PyPSA (toggle `active`,
   re-determine the topology, run `lpf` on Texas2k). The rank-2 screen costs about 10 µs per pair. Texas2k at K = 25
   is 76,050 pairs.
5. **`lpf` leaves stale `p0` on inactive branches.** They keep their last value instead of reading 0. Mask
   inactive branches whenever reading results; the test does.
6. **Different slack rule when the slack is cut off.** PyPSA picks the new slack of a sub-network itself. Chat
   LMP's rule (`network.pick_ref`) is the largest unit by Pmax.
   - **Measured:** the Texas2k pair (2712, 0) islands bus 0, the case reference. The post-pair maximum loading is
     294.4% with our rule and 293.9% with PyPSA's.
   - **Supplied since stage 1:** the PyPSA engine's solve copy sets `control = "Slack"` on the kernel's reference
     unit for each live island (`pypsa_model/solve.PypsaEngine`). A port that builds its post-pair solve copies
     that way keeps the oracle's numbers.
7. **No reactive limits in AC.** `pf` has no PV→PQ switching: there are no `q_min`/`q_max` checks, only `q_set` for
   PQ units.
   - **Supplied since stage 1:** `PypsaEngine.ac` runs `pf` inside the kernel's PV→PQ outer loop over
     `gs_qmin`/`gs_qmax`, and the switched set is the kernel's.
   - **What still stops the confirmation from moving:** a solve copy costs one topology preparation, and every pair
     is a new topology. On Texas2k an AC outage click (a new topology, then the solve) costs 1.9 s on PyPSA against
     25 ms on the kernel ([../pypsa.md](../pypsa.md) "Speed and memory"), and PyPSA's Newton has no line search.
     N-1 keeps its AC on the kernel for the same reason (`Session.n1`), and so does
     `n11`.
   - **Warm starts:** `use_seed` seeds from the network's stored results. For N-1-1 each pair must start from its
     first outage's AC state, so that state is written into `buses_t` before each pair.
   - **Worker pool:** each worker holds its own `Network` and toggles `active`.
8. **What PyPSA does give.**
   - `pf(distribute_slack=True)` maps onto a distributed reference.
   - Transformers have `tap_ratio`, `tap_side`, `tap_position` (with `transformer_types`) and `phase_shift`.
   - `ShuntImpedance` has `g`/`b`.
   - The DC screen needs none of these beyond what `calculate_B_H` folds in.
   - The AC confirmation needs all of them, through `pf`.

## Oracle for the port

`tests/test_n11.py` stays the yardstick:

- **Rank-2 against re-factorization:** post-pair flows within 1e-9 of rating; measured 4e-14.
- **Every screening path against brute force:** loading, counts, added overload, islanded buses and lost load. The
  paths are Woodbury, the second outage's own island, and re-factorization (new islands and islands that hold the
  reference).
- **The same rank-2 code on the case Network's B and H against PyPSA's `lpf`.**

The full run is a reference point for speed:

- **Texas2k:** K = 25 and M = 50 take 25 s, of which the DC screen of 76,050 pairs is about 1 s and the rest is pool
  start-up and AC. The machine was at load average 30.
