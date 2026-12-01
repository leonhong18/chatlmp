# Troubleshooting

*Part of the [Chat LMP documentation](../index.md).*

Symptom, cause, fix. Every CLI error is one JSON document on stdout, `{"error": {"code", "message", "fix",
"details"}}`, and its exit code says what kind: 2 malformed request, 3 not found, 4 not built, 5 solve failed,
6 still running, 7 cancelled, 8 refused ([exit codes](../reference/cli.md#exit-codes)). Read the `fix` line first.

## Solves

### AC does not converge

A stressed Texas2k scenario has no AC solution with reactive limits on (voltage collapse in West Texas). Wind at
96% of nameplate converges here; 98% exits 5:

```
uv run chatlmp ac --case texas2k --edit "renewables fraction=0.98" --limit 1
{"command": "ac", …, "converged": false, …, "diagnostics": {…, "message": "did not converge in 30 iterations", …},
 "hint": "AC solve failed with reactive limits on (did not converge in 30 iterations): the case as edited may have no AC solution (try --no-enforce-q-limits, --flat, fewer edits, or dc)", …}
```

The UI keeps drawing the last solution and says so ("AC did not converge (…). Showing the last solution; try DC or
relax the scenario."). Lower the wind or load, or solve DC. With
`--no-enforce-q-limits` the same case converges, so the reactive limits are the reason.

### A case is unavailable (exit 4)

Its data is not in `$CHATLMP_DATA`: the sample cases come from `scripts/fetch_cases.py`. The welcome view gives the
reason and the case picker adds "(not built)". With an empty data directory:

```
uv run chatlmp dc --case texas2k
{"error": {"code": "unavailable", "message": "case 'texas2k' is not available: Texas2000_June2016.m,
 Texas2000_June2016.AUX missing in …/cases/texas2k; run `uv run python scripts/fetch_cases.py`", "fix": "build or
 fetch it first: `chatlmp doctor` lists what is missing and names the docs section on getting each (a plug-in's case,
 in its package's guide; docs/data.md, docs/import.md)"}}
```

Run the command in the message ([data.md](../data.md)). A case a plug-in adds names its own build step, and
`uv run chatlmp doctor` lists its missing inputs under `inputs`, each with the guide that says how to get it.

### Unknown case or element (exit 3), malformed edit (exit 2)

```
uv run chatlmp dc --case texas3k
{"error": {"code": "not_found", "message": "unknown case 'texas3k'", "fix": "cases: texas2k, ieee118, ieee300
 (`chatlmp cases list`)"}}

uv run chatlmp dc --case texas2k --edit "branch_status branch=99999 on=false"
{"error": {"code": "not_found", "message": "no branch 99999 (row 99999 is not in this network: out of range, or
 removed by an edit)", "fix": "list them with `chatlmp cases show texas2k --elements branch`; elements an edit added
 are reached by the name their add op gave them"}}
```

A case a plug-in adds is unknown, not unavailable, when that plug-in is not installed: `chatlmp doctor` lists the
plug-ins loaded.

Element indices are 0-based rows; `from-to-ckt` uses external bus numbers. `chatlmp cases show <case> --elements
branch --query "<name>"` finds them. A misspelt op (`branch_stat`) returns `invalid_input` with the list of ops
(`chatlmp edits`). Check that an edit applied: `provenance.edits` echoes it.

## Running the app

### No basemap

`scripts/dev` prints "note: no basemap archive; the map draws without a basemap" and `/api/health` returns
`"basemap": false`. Run `scripts/extract_basemap.sh <north-america.pmtiles>`, or point `CHATLMP_BASEMAP` at a `.pmtiles` file
([where to get one](../data.md#basemap)). The network draws and solves without it.

### A port is in use, or a second worktree is running

`scripts/dev` binds 8770 and 5180, and stops when either is taken (Vite runs with `--strictPort`):

```
CHATLMP_API_PORT=8790 scripts/dev --api        # with 8790 already taken
ERROR:    [Errno 48] error while attempting to bind on address ('127.0.0.1', 8790): address already in use
```

Stop the other copy (`lsof -i :8770 -i :5180`), or move this one with `CHATLMP_API_PORT` and
`CHATLMP_UI_PORT`. `CHATLMP_UI_URL` points the e2e smoke test at the moved UI; `chatlmp ui` prints
links on `CHATLMP_UI_PORT`.

### Old numbers after a rebuild, or a result looks stale

The running API and MCP server keep each loaded case in memory and check its files on every load: a case whose files
changed on disk (fetched again, or rebuilt by a plug-in's build) loads again. A session already open in the UI keeps
the network it started with, so restart `scripts/dev` after a rebuild. The CLI loads cases per process.

Results are cached by **run hash** (engine source, case tables, edits, inputs), so a rebuilt case or a code change
misses the cache by construction. An identical request returns `"cached": true` in `provenance`; `--no-cache`
(`cache: false` in a sweep spec) forces a solve.

## Jobs, MCP and sweeps

### A job is `lost`, `failed` or `cancelled`

Long work (`n1`, `scopf`, `timeseries`, `atc`, `hosting`, sweeps, tuning) is a job: `queued`,
`running`, `done`, `failed`, `cancelled` or `lost` (its process died). `jobs results` on a lost job says "it died"
with the fix `chatlmp jobs resume <id>`; resuming keeps what was solved. `--wait <s>` exits 6 while a job runs:
poll `chatlmp jobs status <id>`.

### MCP refuses an uploaded case, or truncates a result

```
{"error":{"code":"refused","message":"case 'upload-0123abcd' is an uploaded model: uploaded models are sealed from
 MCP agents","fix":"start the server with `chatlmp mcp --allow-uploads` to let this agent see uploaded models"}}
```

Uploads may be CEII, and an agent's model may run off this machine: use `--allow-uploads` only when you mean it.

An `edits_file` or `patch_out` outside the server's working directory and the agent store's `edits/` folder is
refused too (`refused`, "… is outside this server's working directory …"): name a path under one of them, or start
the server with `--allow-writes` ([agents.md](../agents.md), "The MCP server").

MCP results are capped at 64 KB (`--max-bytes`). A `truncated` block lists what was cut and a fix naming only
what that command has: for `dc`, lower `limit`, drop `full`, or write every table from a shell with `chatlmp dc
--case texas2k --format parquet --out <dir>`; for a listing such as `commands`, ask for part of it (`group`).
Running the command from a shell, which is not capped, or starting the server with a larger `--max-bytes` always
works. `dc` with `full: true` on Texas2k keeps every table, each shortened by rows.

### A sweep spec is "not valid YAML"

YAML cannot parse `[` inside a flow list: `metrics: [summary.max_loading, branch.loading[2947]]` fails with
"expected ',' or ']', but got '['". Write bracketed selectors as a block list, one `- branch.loading[2947]` per
line, as in `examples/sweeps/corridor.yaml`.

## Studies

### N-1 is slow

Full AC N-1 runs on the worker pool (`CHATLMP_WORKERS`), worst DC outages first: about 5 s for Texas2k's 3,043
outages with 10 workers, and longer on a larger model. `chatlmp doctor` prints the worker count (`workers`). An edit
in the UI cancels the run. For a quick look, Top 25 (`--ac-top-k 25`) is a labelled fast screen.

### Time-series λ reads thousands of dollars

A row no dispatch can enforce prices the buses behind it at its Att. P penalty, and a sliver of such load lifts
the load-weighted λ. The public models are not N-1 secure below 345 kV, so the time series monitors 345 kV by
default (`monitor_min_kv: 0` brings the pockets back). Read `lmp_median` and `penalty_load_share` beside λ, or cap
the pockets with `penalty: 5000` ([timeseries.md](../timeseries.md)).

### A date has no data (exit 3)

The time series runs only the hours its inputs cover. The bundled synthetic day covers 2026-10-10:

```
uv run chatlmp timeseries --case texas2k --inputs examples/timeseries/texas2k-day.csv --start 2019-01-01
{"error": {"code": "not_found", "message": "the inputs file texas2k-day.csv has no hour 2019-01-01T01 (24 of 24 hours
 missing); it covers 2026-10-10T01..2026-10-10T24", "fix": "pick hours the file covers (--start 2026-10-10), or add
 them to the file", …}}
```

Without `--inputs` and with no plug-in that provides hourly inputs, it exits 2 and names the bundled file. The file's
format is in [timeseries.md](../timeseries.md), "The inputs file".

## See also

- [Getting started](getting-started.md)
- [FAQ](faq.md)
- [Agents: output conventions and jobs](../agents.md)
- [CLI reference](../reference/cli.md)
- [Data, sources and terms](../data.md)
