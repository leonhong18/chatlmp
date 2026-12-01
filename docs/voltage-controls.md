# Voltage controls: tap changers and switched shunts

*Part of the [Chat LMP documentation](index.md).*

An imported planning model (PSS/E RAW) says which transformers change taps under load and which shunts switch,
and the voltage band each one holds. Without those controls, an AC solve of such a model holds every tap and shunt
at the position the file was saved at. A load change or an edit then gives voltages that the real system would have
corrected. `chatlmp.controls` adds them:

- **On-load tap changers (LTC):** windings with PSS/E COD = 1 hold the voltage of their controlled bus (CONT)
  inside VMI-VMA. They move in NTP steps between RMI and RMA.
- **Switched shunts:** MODSW 1 (discrete) or 2 (continuous) hold the voltage of SWREM (or their own bus) inside
  VSWLO-VSWHI, using the admittances their blocks can make.

Every AC solve of a case with controls runs them, on whichever engine solves it (the kernel or PyPSA): in the UI,
the API, the `ac` command and its MCP tool, and as the base of N-1. See [Where the controls run](#where-the-controls-run).

## Reading the controls

`importers/psse.py` puts the controls in `case.meta["controls"]`, keyed by external bus numbers and branch rows,
plain JSON:

```json
{"source": "psse-raw",
 "ltc": [{"branch": 32, "winding": 1, "bus": 154, "vmin": 0.98, "vmax": 1.0, "tap_min": 0.95, "tap_max": 1.05,
          "steps": 10, "sign": -1, "name": "152-153 #T3"}],
 "shunts": [{"bus": 3021, "id": "1", "controlled": 3021, "vmin": 1.0, "vmax": 1.0, "b_init": 496.78,
             "mode": "continuous", "adjm": 0, "blocks": [[2, 200.0], [1, 100.0]], "states": [0.0, 200.0, 400.0, 500.0],
             "name": "3021 #1"}]}
```

- **Tap ratios** are in the case's own units: MATPOWER's TAP of the winding's branch, on its from side. RMA and RMI
  go through the same CW conversion as WINDV (and t2 for two-winding transformers). Each leg of a three-winding
  transformer carries its own winding's control.
- **`sign`** is PSS/E's side convention: +1 when the controlled bus is on the winding's own side (its own bus, or a
  remote bus with CONT < 0), so raising the tap raises it. The loop only uses it when it has no sensitivity.
- **Shunt `states`** are the admittances (MVAr at 1 p.u.) the blocks can make. ADJM 0 switches blocks on in input
  order and off in reverse, reactors and capacitors each counting from zero. ADJM 1 allows any total. The case's bus
  shunt still holds BINIT, and a position replaces it.
- **The record layouts:** switched shunts are read as v29-30, v31-34 (ADJM, STAT; v34 with or without NREG) and v35
  (an ID, SWREG/NREG, and (S, N, B) blocks). Winding lines are read with NOD after CONT (v35), with NOD last (PSS/E
  34.8, told apart by the file's `@!` header), or without NOD. PSS/E 34.8 also writes a switched shunt's NREG after
  its blocks. Every in-service switched shunt keeps its raw control fields in `meta["psse"]["shunts"]`, whatever its
  mode.
- **What is not modelled** is a warning, and the device stays at the file's position: COD 2 (reactive flow), 3 (phase
  shifters), 4 (DC line quantities), 5, and MODSW 3-6. A negative COD is PSS/E's "control off": a note, and the
  device stays put. A winding with an impedance correction table keeps the correction at the file's ratio while its
  tap moves (warning `ltc-tab`).

## The loop

`controls.loop.run(network, controls, initial)`:

1. **First solve.** The network as given. If every controlled voltage is inside its band, that solve comes back
   unchanged, and the loop never touched it.
2. **Continuous shunts first.** If any continuous shunt is outside its band, they take one coupled Newton step:
   S Δb = ΔV, where S[a, k] is the voltage at a's controlled bus per MVAr of shunt k. It is least squares when two
   shunts control one bus. They aim just inside the band and stop within 1e-5 p.u. Discrete devices wait for them,
   so they never step on a transient operating point. Every controlled bus of a continuous shunt gets its
   sensitivity, however many there are. A continuous shunt with no usable step (no sensitivity at its controlled
   bus) lets the discrete devices have the round, and the loop never reports settled while it is outside its band.
3. **Discrete devices.** Each tap or discrete shunt outside its band moves toward it. The move is sized from dV/du at
   its controlled bus, taken from the converged Jacobian by the adjoint (one solve of Jᵀλ = e per controlled bus,
   for up to 256 controlled buses a round; a device beyond that steps once per round).
   It covers 80% of the gap, and always at least one step. The device therefore stops at the first position inside
   the band, where one step per round would also stop, but in a few rounds instead of one round per step.
4. **Re-solve**, warm from the previous solution (on the kernel, from its reactive-limit state too). A re-solve
   that diverges is retried from the case's voltages, then with the round's moves halved, up to four times (a tap
   that moved less than half a step stays where the round put it). If it still diverges, the loop keeps the last
   converged solution, discards the round, and stops.
5. **Repeat** until nothing moves, or 40 rounds.

Each device ends with a status:

| Status | Meaning |
|---|---|
| `ok` | its controlled voltage is inside the band |
| `limit` | outside, with the device at its last position in the direction it needs |
| `held` | a generator holds the controlled bus's voltage, so the device has nothing to act on. A shunt on a bus a generator holds is `held` too: it would only move that generator's Q |
| `hunting` | it reversed direction twice: its band is narrower than one step's effect, so it stays where it is |
| `outside` | outside the band when the loop stopped early: the round cap, a re-solve that diverged, or a continuous shunt with no usable sensitivity |
| `unsolved` | the first AC solve did not converge, so there are no voltages to judge it by and no control acted |
| `out` | its branch or bus is out of service (whatever the solve did) |

`ControlResult.summary()` is the block an AC result carries: `{converged, rounds, ltc, shunts, ltc_moves,
shunt_moves, status: {ok, limit, …}, message}`. Here `converged` means the loop settled, and `rounds` counts the
rounds whose moves were kept. `ControlResult.tables()` gives one row per device: position before and after, steps,
the controlled voltage and the status.

## The network interface

The loop asks a solver for four things (`controls.loop.ACNetwork`):

| Member | What it returns |
|---|---|
| `solve(state, warm)` | a `Solved` at the tap ratios and shunt admittances of `state`: converged, complex V, the bus admittance matrix Y, the PV and PQ buses, energized buses. Buses are indexed by case row |
| `tap_on()` | which tap branches are in service |
| `tap_terms(solved, i)` | for tap changers `i`: the tap-side bus f, the other bus t, the two-port admittances yff, yft, ytf with the tap included, and the ratio |
| `base_mva` | the MVA base of Y |

Everything else is generic: the Jacobian is rebuilt from Y and V (MATPOWER's polar form), and ∂S/∂tap comes from
yff ∝ 1/τ², yft, ytf ∝ 1/τ.

`controls.adapter.CaseNetwork` provides that interface over any AC solver of a `Case`, given as one callable,
`pf(case, V0, q_start, ybus) -> ACResult`: solve the case at a control position (`adapter.apply` writes the
position's TAP and BS into a shallow copy), warm from `V0`. Y, the bus types and the two-ports come from that case,
so the sensitivities are the same whichever engine solved. A re-solve starts from the previous voltages (and, on the
kernel, its reactive-limit state); one that diverges is tried again from the case's voltages.

- **The kernel** (`adapter.kernel_pf`): `engine/acpf.ac_power_flow`, called as it is.
- **PyPSA** (`adapter.pypsa_pf`): `pypsa_model/solve.PypsaEngine.ac`, the session's PyPSA AC (`n.pf` inside its
  PV→PQ loop), after `PypsaEngine.set_positions(case)`. That writes each changed transformer's `tap_ratio`, and puts a
  bus's change in BS on a ShuntImpedance of its own (`gs_control <bus>`, added at b = 0 the first time, `b_pu` =
  MVAr since PyPSA's per unit is on 1 MVA), so the network's own shunts stay as built. The B and Y matrices are
  rebuilt on the next solve. `set_positions(None)` puts the cached solve copy back at the file's positions, which the
  session does after every controlled solve.

`controls.solve(case, topo, controls, pf, first)` runs the loop from a first solve the caller already has, and
returns the final `ACResult` (iterations, mismatch history and timings summed over every solve, plus `control_ms`),
the `ControlResult` and the case at the final positions. `controls.solve_kernel(case, topo, controls, …)` does the
whole thing on the kernel.

### What PyPSA lacks, and how Chat LMP covers it

| Gap in PyPSA 1.2 | Consequence | How it is covered |
|---|---|---|
| No control data: no controlled bus, band or step count on a Transformer (`tap_min`/`tap_max`/`tap_step` exist only through standard types), no blocks or modes on a ShuntImpedance | the importer's data has nowhere native to live | `case.meta["controls"]`, which the Network keeps in `n.meta["gs"]` (docs/pypsa.md), keyed by case rows |
| No outer loop in `pf`, no tap or shunt control | nothing moves | `controls.loop` around `PypsaEngine.ac` |
| No reactive limits in `pf` | — | `PypsaEngine.ac` runs the kernel's PV→PQ switching around `n.pf` (docs/pypsa.md), so a bus a generator holds at its limit becomes PQ for the controls too |
| No Jacobian or sensitivity output from `pf` | — | rebuilt from Y and the solved V (exact: the same sensitivities on both engines) |
| Each `pf` call costs about 0.2 s of pandas overhead, even on 6 buses | a controlled solve on PyPSA takes about 1 s on PSS/E's sample case (14 ms on the kernel) | the sensitivity jumps keep rounds to a handful (3 on the fixture, 4 on PSS/E's sample case) |
| No tap-dependent impedance (impedance correction tables) | the same on the kernel | held at the file's ratio, with a warning |

## Where the controls run

- **Sessions** (`session.Session._solve_ac`): every AC solve of a case with controls runs the loop around the engine
  that solves it (`engine=kernel` or `pypsa`, the session's per-operation default otherwise). Each solve starts from
  the file's positions, so a result never depends on the solves before it. The session setting `ac_controls` (the
  approximation catalogue's `ac_controls`, on by default) turns them off; a case without control data never enters
  the loop, so its solves are unchanged. After a structural edit (docs/flexibility.md) each tap changer follows its
  transformer by element name, and a device whose branch or bus was removed drops out.
- **API:** an AC result carries `controls` (the summary above) when the case has controls; `PUT
  /api/sessions/{sid}/approximations {"ac_controls": false}` holds them (docs/api.md).
- **CLI and MCP:** `chatlmp ac` (MCP tool `ac`) reports `controls`; `--full` adds the `ltc` and `shunt` tables
  (also in Parquet), and `--no-controls` holds the devices at the file's positions (docs/agents.md).
- **UI:** the Solve panel counts the tap steps and shunt switchings and says how the loop ended; the Lab lists
  `ac_controls` with its toggle.
- **N-1** holds every control at the base solve's positions (PowerWorld's and PSS/E's default for contingency
  screening): its outages solve on `Session.held_case`, the case at those positions. `meta["patch"]["controls"]`
  carries them (`controls.positions`: changed TAP by branch row, BS by bus row) beside the network edits, and pool
  workers set them after replaying the edits (`engine/parallel._patched`), so every outage sees the same case. The
  DC screen uses that case too.
- **Not yet:** transfer capability, hosting, SCOPF and the time series are DC studies on the file's tap positions;
  switched shunts do not enter DC.

## Validation

| Check | Result |
|---|---|
| pandapower 3.5 `DiscreteTapControl` (one with a remote bus, a subclass reading bus 6) and `DiscreteShuntController`, on the fixture built directly in pandapower | the same final positions (taps −2, −3; 4 capacitor steps); \|ΔV\| 1.4e-10 p.u. at every bus |
| A session's AC on PyPSA against the kernel, controls acting (`tests/test_voltage_controls.py`, both engines) | the fixture: the same positions and rounds, \|ΔV\| 1e-15 p.u.; afterwards the PyPSA solve copy gives the plain solve again digit for digit |
| The lab row `ac_controls` (docs/approximations.md): PSS/E's sample case on both engines | every device at the same position, \|ΔV\| 6e-11 p.u. at every live bus; adopted, so the controls are on by default |
| N-1 on the fixture | the outages solve on the base solve's positions; the job's patch rebuilds the same arrays in a pool worker |
| Adjoint sensitivities against central finite differences | rtol 1e-5 (taps and shunts) |
| A case whose controlled voltages are in band | the plain solve, array for array (`np.array_equal`), with the same iterations |
| PSS/E's sample case (savnw, `t_psse_case3.raw` from MATPOWER's test files): 5 tap changers and 5 switched shunts | settles in 4 rounds. The continuous shunts on the DC converter buses 3021/3022 come down from 497/597 to 69/96 MVAr and hold 1.0 p.u.: they make up for the converter reactive draw the importer does not model. The median \|V − PSS/E's solved V\| over its 40 buses drops from 0.028 to 0.008 p.u., the largest from 0.172 to 0.045 |

Fixtures: `tests/fixtures/psse/v33_controls.raw` (two tap changers, one remote; a six-step capacitor bank; one
winding with COD −1), and the v29, v31 and v35 fixtures for the switched-shunt layouts.
