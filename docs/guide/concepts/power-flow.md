# Power flow

*Part of the [Chat LMP documentation](../../index.md).*

> **Engine:** Chat LMP's own kernels solve this by default, on the case's PyPSA Network; `--engine pypsa` (or the Lab panel's engine rows) runs PyPSA's solvers instead, for comparison ([pypsa.md](../../pypsa.md#the-end-state)).

Chat LMP solves two power flows on the edited network. **DC** is linear and lossless (|V| = 1 pu, resistance
ignored) and takes milliseconds: use it for screening, outages, transfers and the OPF, knowing it cannot see voltage
or reactive power (the lab measured it up to 37% of a rating off AC on Texas2k; IEEE 118 and 300 carry no ratings, so
there it measured the error against the larger of the branch's AC flow and the base MVA: up to 47% and 115%,
[approximations](../../approximations.md)).
**AC** is Newton-Raphson with generator reactive limits: use it for voltages, losses and the real loading. In the
UI they are the Solve tool (S), or D and A from anywhere; from an agent, `chatlmp dc` and `chatlmp ac`.

Reactive limits are on by default (`--no-enforce-q-limits` turns them off). A unit that hits its limit is held there
and released again if the voltage swings back, so the answer does not depend on the starting point: on Texas2k a
flat start (`--flat`) and the case start both give 1,044.1 MW of losses and 65 units at a limit.

```
$ uv run chatlmp ac --case texas2k --limit 3
{"command": "ac", "schema_version": 2, "mode": "ac", "converged": true,
 "summary": {"load_mw": 49775.5, "gen_mw": 50819.6, "losses_mw": 1044.1, "max_loading": 83.2, "max_loading_branch": 891,
             "violations": {"overloads": 0, "voltage": 0, "rated": 3043}, "solve_ms": 23.93, "iterations": 8,
             "method": "newton", "warm_start": false, "islands": 1, "dead_buses": 0},
 "top_loaded": [{"branch": 891, "label": "Troy 2 G0 – Troy 2 115 #1", "p": 9.3, "loading": 83.2, "rating": 12.84, …}, …],
 "voltage": {"min": [{"bus": 34, "name": "Little Elm 115", "kv": 115.0, "vm": 0.9701, "va": -17.62}, …],
             "max": [{"bus": 345, "name": "Denton 2 115", "kv": 115.0, "vm": 1.049, "va": -19.17}, …]},
 "diagnostics": {"q_limited": 65, "message": "converged", …}, "provenance": {…}}
```

`chatlmp dc --case texas2k` returns the same shape without voltages: `gen_mw` equals `load_mw` (49,775.5 MW),
`losses_mw` is 0 and the most loaded branch reads 81.2%.

## What the numbers mean

- **Loading** is a percentage of rate A: |P| / rate A in DC, the larger end |S| in MVA in AC. An unrated branch has
  no loading (`null`); IEEE 118 and 300 carry no ratings, so their lists rank by flow.
- **Violations**: `overloads` counts branches over 100%, `voltage` live buses outside their own limits, `rated` the
  rated branches.
- **Losses** (AC only): 1,044.1 MW on Texas2k, 2.1% of load, which is why AC generation is 50,819.6 MW.
- **Islands**: a part of the network stays live only with both generation and load; the rest is de-energised and
  counted in `dead_buses`. Opening Fort Worth 16's step-up transformer (branch 2631) gives `dead_buses: 1`.
- `q_limited` is the number of units held at a reactive limit. Units are switched to their limit (and released
  when their bus voltage crosses its setpoint) over rounds of solve-then-switch, at most 20; a set still changing
  when the rounds run out is reported as not converged ("reactive limits still switching after 20 rounds"), never
  as converged. Texas2k settles in three.

## When AC does not converge

A stressed case can have no AC solution with limits on. Texas2k's base case runs wind at about 40% of nameplate;
`renewables fraction=0.97` still solves (5 overloads, 175 buses outside limits, the lowest at 0.77 pu), 0.98 does not:

```
$ uv run chatlmp ac --case texas2k --edit "renewables fraction=0.98"; echo "exit $?"
{"command": "ac", "schema_version": 2, "mode": "ac", "converged": false,
 "summary": {"load_mw": 49775.5, "solve_ms": 102.28, "iterations": 39, "method": "newton"},
 "diagnostics": {"q_limited": 120, "message": "did not converge in 30 iterations", "last_mismatch_mw": 45.60007787870537,
                 "timings": {…}, "history": [{"p": 47.192542949565464, "q": 13.707107497030199, "bus": 1223}, …]},
 "hint": "AC solve failed with reactive limits on (did not converge in 30 iterations): the case as edited may have no AC solution (try --no-enforce-q-limits, --flat, fewer edits, or dc)"}
exit 5
```

A diverged solve exits 5 (`solve_failed`) with no flows: `history` holds the last five iterations' largest P and Q
mismatch (MW, MVAr) and the worst bus (a row index). The same edit solves in DC. In the UI the map keeps the last
solution and says so.

## How it is checked

`uv run pytest` pins AC to PYPOWER (IEEE 118/300, within 1e-9 pu), pandapower (IEEE 118 and Texas2k, within 1e-8 pu)
and PowerWorld's stored Texas2k solution with reactive limits (within 5e-4 pu and 0.05°; 1.5e-4 pu and 0.015° measured
on 2026-12-01), and DC to pandapower within 1e-6 MW. With limits on, both engines
match pandapower's `enforce_q_lims` on IEEE 118 (the same 6 units at a limit, 1e-9 pu) and frozen goldens of the
voltages and limited units on IEEE 118, IEEE 300 and Texas2k (`tests/test_qlimits.py`). The full table is in the
README's "How accurate is it?" section, at the repository root.

![The Solve tool after an AC solve of Texas2k: converged in 8 iterations, losses, Q-limited units, islands and a voltage contour (Thermal dark)](../../screenshots/thermal-dark-solve.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

## See also

- [Solve](../tools/solve.md): the UI tool
- [Contingencies](contingencies.md): the AC solve on every outage
- [Glossary: AC power flow](../glossary.md#ac-power-flow), [DC power flow](../glossary.md#dc-power-flow)
- CLI: [`dc`](../../reference/cli.md#chatlmp-dc), [`ac`](../../reference/cli.md#chatlmp-ac); MCP: [`ac`](../../reference/mcp.md#ac)
