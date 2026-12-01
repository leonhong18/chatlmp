# Chat LMP API

*Part of the [Chat LMP documentation](index.md).*

Base URL `http://127.0.0.1:8770` (the UI reaches it through Vite's proxy on :5180). The API refuses other hosts, and
other web pages' state-changing requests and WebSockets ([security.md](security.md)). Schema: `/openapi.json`
(and an interactive explorer at `/docs` with `CHATLMP_API_DOCS=1`, which loads it from a CDN). All responses are
JSON; arrays are **columnar and aligned with the network's index
order** (bus *i*, branch *k*, generator *g* as listed in the network payload), with floats rounded to the
precision the data carries (MW to 0.1, p.u. to 1e-4, $/MWh to 0.001). NaN/∞ become `null`. Errors are JSON too,
`{"detail": …}`: a path under `/api/` that no route matches is 404 and a route called with another method 405, also
when a built frontend (`frontend/dist`) is served at `/`.

**A case's notice** (its provider's caveat: a reconstruction's sources, its licence, "not endorsed") is in
`GET /api/cases` (each case's `notice`) and in every session's network payload (`case.notice`, returned by
`POST /api/sessions` and `GET /api/sessions/{sid}/network`); the UI shows it under the top bar on every view. Result
payloads (a solve, an OPF or SCOPF, contingency, PTDF, LODF, time series, reproduce, the WebSocket's `edited`
message) carry no notice of their own: each belongs to a session, and that session's network payload has it. A client
that shows a result away from the UI shows its session's `case.notice` with it. The CLI and MCP results carry it on
each result ([agents.md](agents.md), "Output conventions").

## Cases and sessions

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | `{ok, basemap}` |
| GET | `/api/cases` | `{cases: [{id, title, description, available, reason, uploaded, default, quick, notice}]}`: registered case providers with availability and, when unavailable, the reason (the sample cases before `scripts/fetch_cases.py`; an upload whose re-import failed says so); `default: true` marks the default case, a case a plug-in marks so once it is built (none in the core alone: the UI then opens nothing on its own); `quick` is the line the welcome view's "Start here" offers a sample case with (null for the rest); `notice` is the notice the case's provider declares (null for the rest; the network payload's `case.notice` has every case's, [extending.md](extending.md#add-a-case)) |
| GET | `/api/tools` | registered tool plug-ins (id, title, key, endpoints) |
| GET | `/api/sessions` | `{sessions: [{id, case, title, version, edits, updated}]}`, newest-used first (created, edited, undone or redone) |
| POST | `/api/sessions` | `{case?: id, mode: "dc"|"ac", snapshot?: id, edits?: [op, …]}` → `{network, state, result, history, approximations}`. Without `case` the default case opens (400 while there is none). With `snapshot` (an agent's case + edits, [agents.md](agents.md)) the case is the snapshot's and each edit is applied as a normal edit, so it is in the undo history. With `edits` (ops in the CLI's terms: elements by case row or name, as a session's `history` logs them) the case opens with them applied the same way: the UI reopens a session the server lost from its history. Unknown case or snapshot 404; made on another build of the case 409; an edit that no longer applies, or is not valid, 400; a case whose files no longer build a model 422 |
| DELETE | `/api/sessions/{sid}/jobs` | stops the session's background jobs (N-1, SCOPF, transfer and hosting): `{cancelled: [kind, …], session}`. The session stays open; the UI calls it for the session it leaves on a case switch. A session already closed or evicted answers `{cancelled: [], session: null}`: it has nothing to stop |
| POST | `/api/sessions/{sid}/snapshot` | `{label?}` → `{snapshot, case, edits, label, ui, cli}`: saves the live session as an agent snapshot (the same id `chatlmp snapshot create` gives for that case and those edits); `ui` is the `/?snapshot=<id>` link, `cli` a ready-to-run command. 400 on a case with no network model (no network edits); 409 on an upload whose re-import failed (its files no longer build a model, so no snapshot of it would open). The edit log keeps every op, also past the 200-step undo history |
| GET | `/api/sessions/{sid}/network` | static network: buses (id, name, kV, area, zone, lon, lat, substation, load, voltage band), branches (from/to index, kind `l`/`t`, kV, rating, R, X, B, tap, circuit), generators (bus, fuel, Pmax, Pmin, nameplate). Grid cases also carry each element's identity ([flexibility.md](flexibility.md), "API"): `buses.key`, `branches.key`, `gens.key` (PyPSA names) and `.user` (added by an edit), `loads` one by one (`key`, `bus` index, `p`, `q`, `on`, `user`), `removed` (the case's elements an edit removed, by kind) and `network_version`. A plug-in's case may add keys of its own (`Plugin.network_payload`, [extending.md](extending.md#plug-ins)) |
| GET | `/api/sessions/{sid}/state` | working state + undo/redo history |

A session is an editable working copy of a case. Several can exist; the store keeps the 12 most recently used (any
request naming a session uses it, as does every message on its WebSocket). Creating a 13th closes the least recently used: its background jobs stop, its
WebSockets get `{"type": "closed", session}` and close with code 4404, and requests naming it get 404 (`no session
…`). The UI then shows "This session has ended" with **Reopen with N edits** (`POST /api/sessions {case, edits}`
from its history) or the case fresh. An API restart loses every session the same way.
The UI opens `/?snapshot=<id>` through `POST /api/sessions {snapshot}`, and its command palette's **Hand this
session to an agent** calls `…/snapshot` and copies `cli`.

## Solving and editing

`POST /api/sessions/{sid}/solve` with `{mode: "dc"|"ac", method?: "nr"|"fdxb", flat?: bool, enforce_q_limits?: bool}`:

```json
{
  "mode": "ac", "version": 3, "converged": true,
  "branch": {"p": [...MW from-end], "q": [...MVAr], "pt": [...MW to-end], "loading": [...% of RATE_A]},
  "bus": {"vm": [...pu], "va": [...deg], "live": [1, 1, 0, ...]},
  "gen": {"p": [...MW], "q": [...MVAr]},
  "summary": {"load_mw", "gen_mw", "losses_mw", "max_loading", "max_loading_branch",
              "violations": {"overloads", "voltage"}, "rated_branches", "solve_ms", "iterations", "method",
              "warm_start", "islands", "dead_buses"},
  "diagnostics": {"history": [{"p": MW, "q": MVAr, "bus": idx}, ...], "q_limited", "message", "timings"},
  "controls": {"converged", "rounds", "ltc", "shunts", "ltc_moves", "shunt_moves",
               "status": {"ok", "limit", "held", "hunting", "outside", "unsolved", "out"}, "message"}
}
```

A diverged AC solve returns `converged: false` with `branch`, `bus` and `gen` set to `null` and only the
diagnostics filled; DC results omit `q`, `vm`. `controls` comes only with AC on a case with voltage controls (PSS/E
tap changers and switched shunts, [voltage-controls.md](voltage-controls.md)): what they did, on whichever engine
solved. The session setting `ac_controls` (`PUT …/approximations {"ac_controls": false}`) holds them at the file's
positions.

`POST /api/sessions/{sid}/edit[?solve=none|dc|ac]` applies one edit and re-solves in the session's
current mode. Body = an op, any of `chatlmp edits` (the full vocabulary and the agent grammar are in
[agents.md](agents.md); the network ops in [flexibility.md](flexibility.md)):

| op | fields |
|---|---|
| `branch_status` | `branch`, `on?` (omit to toggle) |
| `branch_rating` | `branch`, `mva` (≥ 0; 0 = unrated), `which?` (`a`, `b`, `c`; default `a`, the limit every tool enforces) |
| `branch_impedance` | `branch` and any of `r`, `x`, `b` (pu) or `x_scale` (> 0) |
| `constraint_limit` | `mw` (≥ 0) and `interface` (an imported interface's name) or `branch` (its rate A) |
| `restore_branches` | — (every branch back to its status in the network) |
| `gen_p` | `gen`, `mw` (clipped to the unit's limits) |
| `gen_v` | `gen`, `pu` (clipped to 0.85–1.15) |
| `gen_status` | `gen`, `on?` (omit to toggle) |
| `load_scale` | one of `area`, `zone` or `bus` (external number), and `factor` (0–3; the change is spread over online units by headroom) |
| `transfer` | `source`, `sink` (`{kind, id}` as for `ptdf`), `mw`, `basis?` (`gen` or `load`): inject at the source group, withdraw at the sink, no unit limits |
| `renewables` | `fraction` (0–1: wind/solar availability as a share of nameplate; a case without nameplate data refuses it) |
| `cost_model` | `model`: one of the session's `cost_models` (`studio`, the fuel-based default, and `case` on Texas2k; `default`, `case` and `uploaded` on uploads; `uploaded` after **Load costs…**); `costs`, optional: the model's own table, unit name → MATPOWER gencost row (what **Load costs…** records, so the edit log carries it) |
| `add_bus`, `add_branch`, `add_gen`, `add_load` | `name` and the element's fields (e.g. `add_gen`: `name`, `bus`, `pmax`, …) |
| `remove` | one of `bus`, `branch`, `gen`, `load` (a bus takes its branches, units, loads and shunts with it) |
| `set` | one of `bus`, `branch`, `gen`, `load`, and attributes by our names or PyPSA's (`pmax` or `p_nom`, …) |
| `reset` | — |

Integer `branch` and `gen` fields are positions in the network payload; the server logs them as the element's case
row (or its name, for an element an edit added). Results stay positional too, and every ranked row (N-1 `items`, OPF
and SCOPF `binding` and `scopf.pairs`, transfer limiters, hosting `top` rows and `elements`, `summary.max_loading_branch`)
carries the element's name beside its position: `key`, `<x>_key`, `<x>_keys` ([flexibility.md](flexibility.md),
"Identity"); match rows across a network edit by it. One exception: a time-series run's `outages` name their elements
as edits do (a case row, a name, a branch's from-to[-ckt]), since API and CLI runs are one job with one run hash. Response: `{edit: label, state, history, result?, network_version,
structure: {added, removed, islanded}}`: when `network_version` changes, `GET …/network` has new arrays (re-resolve a
selection by `key`); `islanded` is `{buses, load_mw}` when the edit cut loaded buses off from generation. `POST …/undo`
and `…/redo` return the same shape (an undone add reads as `removed`; a `reset` reads as removing every element an
edit added and adding back every case element an edit removed). Undo applies the steps the edit recorded to
reverse itself and restores the working state exactly; redo applies the op again. A bad op is 400 (404 for an
element that does not exist), with the agent error's `fix` in `detail`.

The edit list ([flexibility.md](flexibility.md), "The edit list"): `history.undo` lists every edit the undo history
holds, each with `label`, `op` and, where it acts on one element, `target` (`{kind, key, name, row}`), `values`
(`{attr: [before, after, case]}`) and `plain` (a person's label); `history.logged` counts older edits only the log
keeps. `PUT /api/sessions/{sid}/edits[?solve=…]` with `{"version", "edits": [...]}` makes those the undo history's
edits, all or nothing, and answers as an edit does (the list's remove and put back); `version` is `history.version`
as the list was read, and a session that has moved on since answers 409 and changes nothing. Its edits are in the
CLI's terms (an integer `branch` or `gen` is a case row), unlike `POST …/edit`'s payload positions.
`GET …/elements?branch=&gen=&bus=` (payload positions) gives the inspectors' editors each attribute `{now, base}`, and
`POST …/reproduce` with `{command: dc|ac|opf|scopf, options?}` the CLI command and the MCP call (`{name, arguments}`)
that run the session's edits. An edit's response carries `patch`, the payload columns a network attribute edit changed
([flexibility.md](flexibility.md), "The edit list").

Every edit, over REST or the WebSocket, goes through the CLI's own validator (`agent/target.parse_edit`) before it
applies: an unknown op or field, a wrong type, a number out of its range, and NaN or ∞ are each a 400 that changes
nothing. Values are read as the CLI reads them (`"on": "false"` is false) and the history keeps the normalised op,
so the live session, its undo history and its snapshot hand-off hold the same edit.

## Tools

Every case in the core has a network model. A plug-in can register a case of another kind with none (a PTDF-form
case, say; `Plugin.session_kinds`, [extending.md](extending.md#plug-ins)): it takes no edits, and the tools that need a
network (LODF, post-outage flows, N-1, transfer capability, hosting, OPF, SCOPF and the time series) answer 400 on it.

| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/api/sessions/{sid}/ptdf` | `{source: {kind, id}, sink: {kind, id}, basis?: "gen"|"load"}`; kind ∈ `bus` (external bus number), `area`, `zone`, `buses` (list), `system` (`id` 0: every unit or load); a `mw` field is accepted and not used | `ptdf[]` per branch, labelled groups, top branches, first-limit transfer capability on the DC base case |
| GET | `/api/sessions/{sid}/lodf/{branch}` | — | `lodf[]` per branch (LODF[k] = −1), `radial`, top affected |
| GET | `/api/sessions/{sid}/post-outage/{branch}` | — | every branch's flow (`p`) and `loading` after that branch opens, exact for the DC model (radial outages included), `radial`, `islanded` buses, `version`, and `base`: `ac` when the flows start from the session's AC solution of this very state, `dc` otherwise (a DC session, an edit left unsolved, or an AC solve that diverged) |
| GET | `/api/sessions/{sid}/contingency/sets` | — | `{n1, imported: null \| {count, source}, monitor: null \| {branches, buses, interfaces, source}}`: what the case can run |
| POST | `/api/sessions/{sid}/contingency/jobs` | `{ac_top_k?: int, limit?: int, source?: "n1" \| "imported", monitored?: bool}`; omit `ac_top_k` for the session default (full AC); `source: "imported"` runs the case's `.con` list, `monitored` (default true) applies its `.mon` set | starts N-1 in the background and returns at once: the payload below plus `job` `{state, done, total, elapsed_s, eta_s, mode, error, stale}`; `state` ∈ `screening`, `running`, `done`, `cancelled`, `failed`; starting a run cancels the previous one |
| GET | `/api/sessions/{sid}/contingency/jobs/current` | `?limit=60` | the same, now: AC results land worst-DC-outage first, so the ranking is valid at any moment |
| DELETE | `/api/sessions/{sid}/contingency/jobs/current` | `?limit=60` | cancels: queued outages are dropped, solves in flight finish; results so far stay (rows without AC keep their DC screen) |
| GET | `/api/sessions/{sid}/contingency/estimate` | — | `{outages, workers, ms_per_outage, full_s, ac}`: a few timed outage solves × outages ÷ workers |
| POST | `/api/sessions/{sid}/contingency` | `{ac_top_k?: int, limit?: int, source?, monitored?}` as for the job | the same sweep, blocking: ranked `items[]` with DC screening results and AC confirmation (overloads, voltage violations, convergence), counts and timings |
| POST | `/api/sessions/{sid}/opf` | `{backend?: "highs"|"linopy"}` | `bus.lmp[]`, `branch.mu[]` (signed shadow price, $/MWh per MW), `binding[]` sorted by shadow price, summary (λ, LMP range, cost, congestion rent); 409 with the reason when the dispatch is infeasible |
| POST | `/api/sessions/{sid}/scopf` | `ScopfOptions` + `limit` + `engine` (`pypsa` \| `kernel`; omitted: the session's `engine_scopf`) (`GET /api/scopf/schema`) | security-constrained dispatch ([scopf.md](scopf.md)), blocking: the OPF-shaped arrays (`bus.lmp`, `branch.p/loading/mu`, `binding[]`, summary) plus `scopf`: `certified`, `lambda`, `bus.energy/congestion[]`, `pairs[]` (element, contingency, shadow price, direction, flow, limit, violation, penalty), `reserves` (MCPC, cleared, requirement), counts, iterations, `inputs_hash`, `engine` (also in `summary`); 409 if infeasible, 400 for a bad option |
| POST | `/api/sessions/{sid}/scopf/jobs` | the same | starts it in the background (`{job}`); iterations are broadcast as `{type: "progress", tool: "scopf", iteration, rows, violations}` |
| GET / DELETE | `/api/sessions/{sid}/scopf/jobs/current` | `?limit=200` | `{job: {state, iterations, error, elapsed_s, stale}, result?}`; DELETE stops after the current iteration; an edit cancels it |
| GET | `/api/sessions/{sid}/scopf/flows/{contingency}` | — | every branch's flow and loading after one contingency (`contingency_id` of a pair; −1 base case) at the last SCOPF dispatch |
| POST | `/api/sessions/{sid}/atc` | `AtcOptions` + `directions: [{source, sink} \| "area:5>area:7"]` (kind also `system`), `basis`, `limit` | transfer capability with contingencies ([hosting.md](hosting.md)), blocking: per direction `fcitc`, `limiters[]` (rank, element, branch, kv, contingency, contingency_id, ctg_branches, mw, otdf, ptdf, p0, limit, headroom, status `binding`/`limiting`, `ac` {status, mw, flow, solves, delta_pct}), `pre_existing` {count, rows}, `pairs`, timings; `counts`; 400 for a bad endpoint |
| POST | `/api/sessions/{sid}/atc/jobs` | the same | starts it in the background (`{job}`); poll the job below (`done`/`total` contingencies screened) |
| GET / DELETE | `/api/sessions/{sid}/atc/jobs/current` | — | `{job: {state, done, total, phase, error, version, elapsed_s, stale}, result?}`; an edit cancels a running job and makes a finished one `stale` |
| GET | `/api/sessions/{sid}/atc/flows/{direction}/{rank}` | — | every branch's DC flow after limiter `rank`'s contingency with its transfer limit applied (`p[]`, `loading[]`, `label`, `mw`) |
| POST | `/api/sessions/{sid}/hosting` | `HostingOptions` (`min_kv` 138, `buses?`, `balance` `gen`\|`load`, `max_mw` 3000, `min_tdf` 0.03, `contingencies`, `monitor_min_kv`, `rating`, `ac_top` 10, `near`) + `limit` | the hosting screen, blocking: `buses[]` (candidate bus indices), per side `gen`/`load`: `mw[]`, `capped[]`, `element[]`, `contingency[]`, `tdf[]`, `median`, `capped_count`, `top[]` (best sites with limiter and AC check), `ac[]`; `elements` and `contingencies` the limiters name; counts and timings |
| POST | `/api/sessions/{sid}/hosting/jobs` | the same | starts it in the background (`done`/`total` monitored elements screened, on the worker pool) |
| GET / DELETE | `/api/sessions/{sid}/hosting/jobs/current` | — | as for `atc` |
| GET | `/api/sessions/{sid}/hosting/site/{index}` | `?side=gen\|load` | one candidate's capability, limiter (element, contingency, tdf, p0, limit, headroom), AC check, and `flows` (`p[]`, `loading[]`) after the limiting contingency with the site at that capability |

`ac_top_k` ≥ the number of outages is a full AC N-1 (exact, solved across the worker pool; the default
everywhere); a smaller K is the DC-shortlist fast screen and `0` is DC screening only. An edit to the
session cancels a running job and marks its result `stale`.

Contingency items also carry `branches` (every branch opened), `gens` (units tripped), `elements` (labels, for
list contingencies; `label` is then the contingency's name), `not_simulated` (an imported contingency's actions
that its results leave out, as its file writes them: load and shunt changes, a `CLOSE`, ...; empty when it ran
whole) and `ac.interfaces` (`{name, mw, loading, missing}` over their rating; `missing` lists the members the `.mon`
names that are not in the case, so the flow is summed over the rest).

## Uploads

Uploaded models stay in `$CHATLMP_DATA/uploads/<id>/` ([import.md](import.md)).

| Method | Path | Body / query | Returns |
|---|---|---|---|
| POST | `/api/uploads` | `{title?}` | `{id, case_id, dir}` |
| PUT | `/api/uploads/{id}/files/{name}` | the file as the raw body | `{name, bytes}`. The body is streamed to disk and refused (413) once it passes 2 GB; a file is stored whole or not at all, so a refused one never replaces the file of its name. On an imported upload it changes the model only at the next import ([import.md](import.md#api)) |
| DELETE | `/api/uploads/{id}/files/{name}` | — | removes one file, so an import it made fail can run again without it: `{deleted, files}` (the files that remain); 404 for a file the upload does not hold. Nothing is re-imported until the next import |
| POST | `/api/uploads/{id}/import` | — | `{case: {id, title, buses, ...}, report}` (422 with the reason when no network model is found or a file fails to parse). Re-importing builds first: on success it closes the case's sessions; on failure the sessions stay open and the case lists as unavailable with the reason ([import.md](import.md#api)) |
| GET | `/api/uploads` | — | `{uploads: [{id, case_id, title, created, files, imported, format, format_label, summary, report}], dir, formats}` |
| GET | `/api/uploads/{id}` | — | one upload with its report |
| DELETE | `/api/uploads/{id}` | — | deletes the files and closes the case's sessions: `{deleted, sessions_closed}` |
| PUT | `/api/sessions/{sid}/costs/{name}` | a cost CSV, MATPOWER `.m` or PowerWorld `.aux` as the raw body | `{report, cost_models, cost_model}`; the session switches to the `uploaded` cost model, an edit carrying the table by unit name (`cost_model` with `costs`): undo takes it back, it follows structural edits, and other sessions on the case never see it. A file that fails to parse is 422 and kept nowhere; on an uploaded case one that parses is kept with the upload (in `costs/`, never with the model's files). Over 2 GB is 413, refused as it streams |

The import `report` is `{format, version, files, counts, warnings: [{message, count, examples}], skipped: [{record,
reason, count, examples}], notes, ms}`. An uploaded case lists as `upload-<id>` in `/api/cases` with
`uploaded: true`; its network payload adds `imported` `{upload, files, format, report, placement, cost_notice,
contingencies, contingency_source, monitor}`.

## Approximations

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/approximations` | the lab's full results (`docs/approximations.json`) |
| GET | `/api/sessions/{sid}/approximations` | session settings + catalogue (active flag, measured error, speedup, verdict) |
| PUT | `/api/sessions/{sid}/approximations` | e.g. `{"ac_method": "fdxb"}`, `{"n1_ac_top_k": 25}`, `{"ptdf_threshold": 1e-4}`, `{"ac_controls": false}`; the engine of one operation `{"engine_opf": "pypsa"}` (`engine_dc`, `engine_ac`, `engine_opf`, `engine_scopf`: `pypsa` or `kernel`) or of all of them `{"engine": "kernel"}` ([pypsa.md](pypsa.md)). Each setting takes only its own type and values (`approx.ApproxUpdate`: booleans as JSON booleans, `ac_method` `nr` or `fdxb`, `opf_backend` `highs` or `linopy`, `n1_ac_top_k` an integer ≥ 0, `ptdf_threshold` in 0, 1)); an unknown setting, a wrong type or value, or `null` is a 400 and changes nothing |

## Time series

An hourly security-constrained dispatch over Operating Days, each hour on its own topology ([timeseries.md](timeseries.md)).
A run is the agent job `timeseries` (`ts-<run hash>`) on the session's case and edits, so the UI and an agent share
runs, the cache and the Parquet files.

| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/api/sessions/{sid}/timeseries/jobs` | `TimeseriesOptions`: `inputs?` (an inputs file's path, a provider's name, or none: the default provider, if a plug-in set one; in the core alone the job then fails with `invalid_input`, naming the bundled file), `start` (default: a file's first day), `days`, `hours?`, `source` (`auto` \| `actual` \| `forecast`) and `as_of?` (read by a provider with data vintages), `load_basis`, `outages[]` (case rows or names, as edits take them), `deenergized`, `warm`, `chain`, plus the SCOPF options (`monitor_min_kv` defaults to 345 kV where the case has it) | starts (or finds) the run detached: `{job: {id, state, progress, error, inputs, target}}`, with `result` when it is already done |
| GET | `/api/timeseries/jobs/{job}` | — | the same, now; once `done` (or `cancelled`), `result`: `summary` (hours, solved, failed, certified, λ mean/min/max, production cost, binding pair-hours, topologies, timings), `notes` (inputs, profile, load basis, installed MW, sources, the no-coupling caveat), `zones`, `top_pairs[]` and `hours[]` (the rows of `hours.parquet`) |
| DELETE | `/api/timeseries/jobs/{job}` | — | cancels after the chains in flight; finished hours are kept |
| GET | `/api/timeseries/jobs/{job}/hours/{YYYY-MM-DDTHH}` | `?limit=100` | one hour for the map: `lmp[]`, `congestion[]` per bus, `p[]`, `loading[]`, `mu[]` per branch, `off[]` (branches out that hour), `pairs[]` (worst first, each with `sf` by zone); `error` for an hour with no dispatch; 404 before it is solved |
| GET | `/api/timeseries/inputs` | — | `providers[]` (each `id`, `title`, `default`, `owner`; the plug-ins' named providers, the default first; empty with the packages in this repository, none of which registers one) and `sample` (the bundled synthetic day: `inputs` and its coverage) |
| POST | `/api/timeseries/inputs?name=` | an inputs file as the body (CSV or Parquet) | stores it under `$CHATLMP_DATA/timeseries/inputs/`, named by its content, after checking it: `{inputs, name, first, last, days[], hours, load[], wind[], solar[], installed}`; 400 with the reason for a file that cannot be read |

## Plug-in routes

The core alone has only the routes on this page. A plug-in mounts its own routers beside them (`Plugin.routers`,
[extending.md](extending.md#plug-ins)), session-bound or not, and its own guide documents them; `/openapi.json` lists
every route the running server has. A plug-in's GET that starts work is checked like a state change
(`Plugin.guarded_gets`, [security.md](security.md)).

## Runs

What agents and people ran: every job (N-1, SCOPF, time series, transfer, hosting, and a plug-in's jobs), sweep,
tune and snapshot under the agent data directory and every upload's own, read by the Runs page and by
`chatlmp runs list|show|open` from one module (`agent/runs.py`; [runs.md](runs.md)). Nothing here solves. Errors: 404
an unknown run, 400 an unknown kind or state, or a run with no network to open (a job of a command that takes no
case), 409 a run whose case has been rebuilt since (nothing is stored; run it again with the command
`GET /api/runs/{id}` gives).

| Method | Path | What it does |
|---|---|---|
| GET | `/api/runs?kind=&state=&case=&limit=200` | the index, newest first: per run `id`, `kind`, `command`, `state`, `case`, `label`, `cli` (the command that runs it again), `created`, `elapsed_s`, `progress`, `error`, `snapshot`; plus `counts` by kind and state, `cases`, `active`, `root`. `kind`, `state` and `case` take comma lists |
| GET | `/api/runs/{id}?limit=20` | one run (or snapshot): `inputs`, `target`, `edit_lines` (its edits as `--edit` text), `reproduce`, `same_run` (whether `reproduce` gives this run id again), `mcp` (tool and arguments), `provenance`, `open` (whether it can be opened, what that opens, and `stale`: why not, as `snapshot list` says) and the detail of its kind: `sweep` (summary, `chart` of the top metric against each parameter, `scenarios`), `tune` (best point, `trace`), `n1` (summary, `worst`), else `summary` and `table` |
| POST | `/api/runs/{id}/open` | `{scenario}`: store the run's network (a job's resolved case and edits, a sweep scenario, a tune's best point) as a snapshot; returns `snapshot`, `case`, `edits` and the `ui` link. The UI then opens it through `POST /api/sessions {snapshot}` |
| GET | `/api/agent` | how to drive this install from an agent: the CLI (`uv run --directory <repo> chatlmp`), `mcp_add` (the `claude mcp add` line), `mcp_json` (any MCP client's config), `data` and `agent_data`, where this server keeps its cases and its agents' runs, beside any store a plug-in keeps (`stores` names them all), and `sandbox`, how an e2e sandbox lays them out |

## WebSocket

`ws://127.0.0.1:8770/api/sessions/{sid}/ws`. Messages are JSON written as the REST replies are (NaN and ∞ as
`null`). The server pushes `{"type": "result", result}` after a REST solve,
`{"type": "edit", label, version, network_version}` after every edit, undo and redo from any client (REST or a
socket),
`{"type": "progress", "tool": "contingency" | "atc" | "hosting", done, total}` during N-1, transfer-capability and
hosting runs, `{"type": "progress", "tool": "scopf", iteration, rows, violations}` after each SCOPF iteration of a job,
`{"type": "scopf", state}` when a SCOPF job ends, and `{"type": "closed", session}` when the store closes the session
(the socket then closes with code 4404; a socket opened for a session the server does not have closes with 4404 at
once). A plug-in's routes may push message types of their own. Clients may send
`{"type": "edit", ...op}` (answered with `{"type": "edited", ...}`), `{"type": "solve", "mode": "ac"}` or
`{"type": "ping"}`.

## Basemap

`GET /tiles/basemap.pmtiles` serves the local PMTiles archive with HTTP range requests (MapLibre reads it
through the `pmtiles://` protocol). `GET /fonts/{stack}/{range}.pbf` serves the map's glyphs: the frontend's copied
Latin ranges, and an empty glyph set for any other range (MapLibre skips it).
