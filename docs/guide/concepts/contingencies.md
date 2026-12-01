# Contingencies

*Part of the [Chat LMP documentation](../../index.md).*

> **Engine:** Chat LMP's own kernels solve this, on the case's PyPSA Network ([pypsa.md](../../pypsa.md#the-end-state)).

N-1 takes out every in-service branch in turn and solves the network **in full AC** for each outage. That is the
default everywhere: the Contingency tool (C), `chatlmp n1` and the MCP tool `n1`. A fast DC screen (LODF) runs
first and orders the AC solves worst first, so the ranking is usable within seconds; the AC solves run on a worker
pool (`CHATLMP_WORKERS`). If the base case has no AC solution, the run is DC only and says so (`base: "dc"`).

**Scoring.** An outage counts the violations it *causes*: an overload on a branch within its rating in the base
case, or a voltage outside limits at a bus that was inside them. `with_new_violations` counts those outages;
`with_violations` also counts outages that only repeat base-case violations; an unsolvable outage always counts.
On Texas2k the two are equal (no base-case violations); on a case whose base case already violates a limit they
differ.

```
$ uv run chatlmp n1 --case texas2k --detach
{"job": "n1-8839270e263d", "command": "n1", "state": "queued", …}
$ uv run chatlmp jobs results n1-8839270e263d --limit 5 --format table
mode                 full
screened             3043
ac_confirmed         3043
with_violations      149
with_new_violations  149
diverged             12
voltage_violations   32
timings.dc_ms        215.8
timings.ac_ms        7,548
…
rank  branch  label                           kv   …  dc                                                          ac
   1    2982  Briscoe 345 – Memphis 345 #1    345  …  {"max_loading": 210.8, "worst": 2189, "worst_label": "Sha…  {"converged": false, …
   2     963  Waco 2 115 – Waco 2 345 #1      345  …  {"max_loading": 161.1, "worst": 925, "worst_label": "Elm …  {"converged": false, …
   3    1403  Alvin 115 – Liverpool 115 #1    115  …  {"max_loading": 105.2, "worst": 1368, "worst_label": "Ple…  {"converged": false, …
```

`diverged` counts outages with no AC solution (likely voltage collapse, which DC cannot see); they rank first.
`voltage_violations` counts solved outages with a voltage outside limits. This run took 7.8 s with other work on
the machine (the README gives 4.5 s on 10 workers, the lab's measure, also taken under load). IEEE 118 has no ratings, so only voltages count there
(`n1 --case ieee118`: 186 outages, 15 with violations, 0.7 s). In `worst[].ac.voltage` the `bus` is a row index; go
by `name`.

## Jobs: progress, cancel, resume

A run is a job `n1-<run hash>`: the same case, edits and options find the same job, and a finished one comes from
the cache. `--detach` returns at once; `--wait 2` returns the handle after 2 s with exit 6 if still running.

```
$ uv run chatlmp jobs status n1-070d5dd3f069
{… "state": "running", "progress": {"done": 624, "total": 3043, "elapsed_s": 3.56, "eta_s": 13.8}, …}
$ uv run chatlmp jobs cancel n1-070d5dd3f069
$ uv run chatlmp jobs results n1-070d5dd3f069
{… "state": "cancelled", "partial": true, "ac_confirmed": 1936, "with_violations": 142, "diverged": 11, …
 "job": {…, "note": "cancelled: these are the results so far"}}
```

A cancelled run keeps what it solved; the rest keep their DC result. Because the worst go first, the run above had
found 142 violating outages after 1,936 of 3,043. `jobs resume <id>` runs it again. In the UI any edit cancels it.

## Top 25 is a fast screen, not the default

`--ac-top-k 25` (the tool's **Top 25**) AC-solves only the 25 worst DC outages; `--ac-top-k 0` is DC only. On Texas2k
the lab found the top 25 misses **83%** of the 149 AC-violating outages ([approximations](../../approximations.md));
run here, it finds 2 of the 12 unsolvable ones. So full AC stays the default.

## Contingency lists and multi-element outages

An imported model's PSS/E `.con` list runs with `--source imported` (any set of branches and units per contingency,
full AC as above), and its `.mon` monitored set applies unless you pass `--no-monitored` ([docs/import.md](../../import.md)).
A case without a list refuses with exit 2. For one multi-element outage, repeat `--outage` in `lodf` or `otdf`
([Sensitivities](sensitivities.md)).

![The Contingency tool after a full AC N-1 on Texas2k: 3,043 outages, 149 with violations, 12 AC unsolvable, and one outage's DC overloads on the map (Thermal dark)](../../screenshots/thermal-dark-contingency.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

## See also

- [Contingency](../tools/contingency.md): the UI tool
- [Power flow](power-flow.md): the AC solve each outage gets
- [Glossary: N-1](../glossary.md#n-1), [LODF](../glossary.md#lodf)
- CLI: [`n1`](../../reference/cli.md#chatlmp-n1), [`jobs status`](../../reference/cli.md#chatlmp-jobs-status); MCP: [`n1`](../../reference/mcp.md#n1), [`jobs_status`](../../reference/mcp.md#jobs_status)
