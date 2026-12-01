# Runs (R)

*Part of the [Chat LMP documentation](../../index.md).*

**What it is:** the page where a person sees what agents (and the UI's hand-offs) ran: every job, sweep, tune and
snapshot, live, with the command that runs it again and a button that puts its network back on the map. Press **R**,
or pick **Runs** in the top bar; **N** returns to the network.

![The Runs page: a sweep's top metric against a parameter, with the scenarios below (Thermal dark)](../../screenshots/thermal-dark-runs.webp)

## Reading the list

Each row is one run: its kind (N-1, SCOPF, Time series, Transfer capability, Hosting, Sweep, Tune or Snapshot; a
plug-in's jobs list under kinds of their own), its state (`queued`, `running`, `done`, `failed`, `cancelled`, `lost`; a snapshot is `saved`),
the case, a name or the command, when it started and how long it took. Running jobs show progress, and new runs appear
on their own (the page refreshes every 2 s while a job runs, every 10 s otherwise). The chips filter by kind; the state
and case filters sit beside them, and all three go into the URL, so a filtered view can be shared as a link.

## One run

Click a row. The detail shows:

- **the command that runs it again**, with **Copy command** (prefixed with `uv run --directory <repo>` so it runs
  from anywhere) and the same call as an MCP tool. `same_run` says whether it would answer from the stored result:
  only while the engine and the case are unchanged, because the [run hash](../glossary.md#run-hash) covers both;
- **its results**: a sweep's metric ranges and a chart of the top metric against each parameter, a tune's best
  point and the objective per evaluation, an N-1 run's counts and worst outages, a failed job's error and its fix;
- **inputs and provenance**: what it ran with, the versions, the case fingerprint and the run hash.

## Open in Network view

![A run opened in the Network view: its case and edits arrive in the undo history (Thermal dark)](../../screenshots/thermal-dark-runs-opened.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

**Open in Network view** saves the run's network as a [snapshot](../glossary.md#snapshot) and opens it on the map,
with its edits in the undo history. A network job opens its case and edits; a sweep opens the scenario picked in its
table; a tune opens its best point; a run with no network (a sweep or tune over a command that takes no case, or a
plug-in job without one) says so. A run made on an earlier build
of the case says so instead of opening on a different network; its command runs it again on the current build.

With no runs yet, the page shows two commands to start one and the line that connects Claude Code to the MCP server.

## From an agent

The page reads the same index as `runs list`, `runs show` and `runs open`:

```
$ uv run chatlmp snapshot create --case texas2k --edit "branch_status branch=1834 on=false" --label "line 1834 out"
{"command": "snapshot.create", "schema_version": 2, "snapshot": "3d65ca3fe7f6", …}

$ uv run chatlmp runs list --kind snapshot --limit 1
{"command": "runs.list", …, "runs": [{"id": "3d65ca3fe7f6", "kind": "snapshot", "command": "snapshot",
  "state": "saved", "case": "texas2k", "label": "line 1834 out", "cli": "chatlmp opf --snapshot 3d65ca3fe7f6",
  "edit_count": 1, …}], "total": 1, "matched": 1, …}

$ uv run chatlmp runs show 3d65ca3fe7f6
{"command": "runs.show", …, "reproduce": "chatlmp snapshot create --case texas2k --edit 'branch_status branch=1834 on=false' --label 'line 1834 out'", …}
```

References: [`runs list`](../../reference/cli.md#chatlmp-runs-list),
[`runs show`](../../reference/cli.md#chatlmp-runs-show), [`runs open`](../../reference/cli.md#chatlmp-runs-open);
MCP tools [`runs_list`](../../reference/mcp.md#runs_list), [`runs_show`](../../reference/mcp.md#runs_show) and
[`runs_open`](../../reference/mcp.md#runs_open). Over MCP an uploaded model's runs stay hidden unless the server was
started with `--allow-uploads`.

## See also

- [runs.md](../../runs.md): the page in full, every kind and the open rules
- [Edits and snapshots](../concepts/edits-and-snapshots.md): what a snapshot is, and the hand-off from the UI
- [Sweeps and tune](../concepts/sweeps-and-tune.md): the runs that fill this page fastest
