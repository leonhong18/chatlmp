# Runs: what agents and people ran

*Part of the [Chat LMP documentation](index.md).*

Agents drive Chat LMP from the `chatlmp` CLI and its MCP server ([agents.md](agents.md)). The **Runs** page (key
`R`) is where a person sees that work, as it runs, and takes it back onto the map. The CLI and MCP read the same index
with `chatlmp runs list|show|open`, and the API serves it at `/api/runs` ([api.md](api.md#runs)). One module,
`packages/agent/src/chatlmp/agent/runs.py`, backs all three.

![The Runs page: a sweep's top metric against a parameter (Thermal dark)](screenshots/thermal-dark-runs.webp)

## What is listed

| Kind | What it is | Where it comes from |
|---|---|---|
| N-1, SCOPF, Time series, Transfer capability, Hosting | a long command run as a job (`n1-…`, `sc-…`, `ts-…`, `atc-…`, `ho-…`); a plug-in's job commands list too, under their command's first word | `job.json` in each run directory |
| Sweep | a design of scenarios (`sw-…`) | the job, plus `sweep.json` and `scenarios.parquet` |
| Tune | an optimiser over inputs (`tu-…`) | the job, plus `tune.json` and `evaluations.parquet` |
| Snapshot | a case and its edits, saved by an agent, a tune's best point or the UI's hand-off | `snapshots/<id>.json` |

Runs of public cases live in `$CHATLMP_DATA/runs/` (or `$CHATLMP_AGENT_DATA/runs/`); runs of an uploaded model stay
under that upload and are listed too. Every row has its kind, state (`queued`, `running`, `done`, `failed`, `cancelled`,
`lost`; a snapshot is `saved`), case, name (a sweep's or tune's `name`, a time series' dates) or
command, when it started and how long it took. Running jobs show their progress; the page refreshes every two seconds
while any job runs and every ten seconds otherwise, so an agent's new runs appear on their own. A refresh that fails (an
API restart) says so above the last index it read and tries again in 5, 10, 20, then every 30 seconds. Filter by kind (the chips), by state and by case; the filters are in the URL
(`?view=runs&runkind=sweep&runstate=done&runcase=texas2k&run=<id>`); a link whose filter no longer applies offers
**Clear filters**.

## One run

Selecting a run shows:

- **The command that runs it again.** `chatlmp n1 --case texas2k --edit 'branch_status branch=1834 on=false'`: the
  CLI flags of its inputs, defaults left out, and `--input '<json>'` for structured inputs such as a sweep or tune spec.
  **Copy command** gives it with `uv run --directory <repo>`, so it runs from any directory. `same_run` says whether it
  resolves to the same run id, so that a finished run answers from its stored result: it does while the engine and the
  case are as they were, not after an engine change or a rebuild of the case (the run hash covers both), and never for
  a command that starts a new run each time. The same call as an MCP tool (`n1` with its arguments) is one click
  below.
- **Its results**, by kind:
  - a sweep: each metric's range, mean and its slope and R² against the chosen parameter (from `sweep summarize`); a
    chart of the top metric (the first that varies) against each parameter, as the mean over the other parameters with
    the min-max band (a random design is binned into 20 bins); the scenarios, largest top metric first. A scenario
    whose dispatch relaxed branch limits at their penalty reads `relaxed` (its status on hover), and the summary and
    the chart leave it out and say how many;
  - a tune: status, method, evaluations (with how many relaxed limits at their penalty), the best point and its
    metrics (saying so when its dispatch relaxed limits), and the objective at every evaluation;
  - N-1: outages, AC solved, those with (new) violations and the unsolvable ones, and the worst outages;
  - any other job: its scalar results and its first table; a failed job: its error and the fix.
- **Inputs and provenance**: what it ran with, the tool and engine versions, the case fingerprint, the run hash, the
  network's snapshot-style id, the seed.

## Open in Network view

**Open in Network view** stores the run's network as a snapshot and opens it in the studio through the usual
`?snapshot=` path, so its edits arrive in the undo history:

| Run | What opens |
|---|---|
| a network job (N-1, SCOPF, time series, transfer, hosting) | its case and edits as resolved when it started |
| a sweep | the scenario picked in its table (default: the first listed): the spec's case with that scenario's edits |
| a tune | its best point (the snapshot the tune saved) |
| a snapshot | itself |
| a job of a command that takes no case | nothing: it has no network |

A run is checked against the case as it is now: one made on an earlier build of the case says so (409) instead of
opening on a different network, and stores nothing; its reproduce command runs it again on the current build. The
detail says so first: its `open.stale` gives the reason `snapshot list` gives ("case rebuilt", "case unavailable", or
"fingerprint scheme changed" for a snapshot stored before cases were fingerprinted as their PyPSA Network), and the
page shows that in place of the button.

## From an agent

```
chatlmp runs list                                  # every run, newest first (JSON)
chatlmp runs list --kind sweep,tune --state done   # filters take comma lists
chatlmp runs show sw-3f2a9c01d4e5 --limit 50       # one run: reproduce command, inputs, provenance, results
chatlmp runs open sw-3f2a9c01d4e5 --scenario 7     # its network as a snapshot, with the UI link
```

Over MCP the tools are `runs_list`, `runs_show` and `runs_open`, with the same inputs and output schemas
(`chatlmp schema 'runs list'`). Uploaded models stay sealed there, as everywhere over MCP: unless the server was started
with `--allow-uploads`, `runs_list` leaves their runs and snapshots out (its counts, cases and totals too), and
`runs_show` and `runs_open` refuse them.

## Getting started

With no runs yet, the page shows two commands to start one (copied with their `uv run --directory <repo>` prefix) and
the line that connects Claude Code to the MCP server (the welcome view's **Agents** action copies the same line). The hand-off goes the other way: **Hand this session to an
agent** in the find box (`/`) saves the session on screen as a snapshot, which then appears here.
