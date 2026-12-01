# Testing

*Part of the [Chat LMP documentation](index.md).*

`uv run pytest` at the repository root runs the core's suite, `tests/`: the unit, reference, API and agent tests, about
1,800 of them, in about ten minutes of wall time on a machine busy with other work, less on an idle one. The longest
checks (full AC N-1 on Texas2k, an install into an isolated venv) are marked `slow`; they run by default, and
`uv run pytest -m "not slow"` leaves them out of a quicker loop (other checks still take several seconds each), as
`-m "not hardening"` does for the agent hardening suites ([below](#the-agent-hardening-suites)). `uv run pytest -m e2e`
adds the browser smoke test (README, "Development"). [ci.md](ci.md) covers what CI runs, on an empty data directory
with only the public test cases, and how to reproduce that locally. A plug-in package's tests are its own suite, run
from its own environment ([below](#plug-in-packages-tests)).

**One component's tests.** The core's tests all stay in `tests/`, and each test module belongs to one component
([architecture.md](architecture.md#components)): the highest component it imports, or the one its top-level
`COMPONENT` names (`tests/components.py`). `--component` selects them, and repeats:

```
uv run pytest tests --component solver                       # the solver's tests alone
uv run pytest tests --component agent --component server     # several (solver, agent, server, ui, docs, product)
```

In an environment that holds only some components (the solver installed alone, say), `pytest tests` leaves out the
test modules of the others and counts them in its summary, so each component's tests run with only it and the
components below it installed. `tests/test_suite_hygiene.py` holds the components to their rules: no module imports
a component above its own, each component declares every third-party package it imports, every module is in exactly
one component, `chatlmp` stays one namespace over the components' folders, and the engine fingerprint (part of every
run hash) changes with an edit in any of them.

The frontend has unit tests of its own: `npm --prefix frontend run test:unit` (`frontend/scripts/unit.mjs`) runs every
`test*` export of `frontend/unit/*.test.ts(x)` through Vite's module runner over a minimal DOM (`frontend/unit/dom.ts`),
with every request answered by the test's own mock, so a panel's state after a failed poll, a changed transfer end or
a key press is checked without a browser or a server. `tests/test_ui_unit.py` runs it inside `uv run pytest` where the
frontend's packages are installed (it skips where they are not), and CI's frontend job runs it ([ci.md](ci.md)). A UI
extension ([extending.md](extending.md#ui-extensions)) can test its own modules on the same DOM: its runner installs
`frontend/unit/dom.ts` before each test file, from its plug-in package's own suite.

The smoke test also checks that replies arriving late or out of order land nowhere wrong (`reply_order` in
`tests/e2e/smoke.py`; alone: `uv run python tests/e2e/smoke.py --races`). Its `Held` helper lets a matching request
reach the server and holds the response until the page has moved on: a solve's reply after another case has opened,
and two quick case switches answered in reverse; an extension's steps ([below](#smoke-segments)) can hold its own
requests the same way. The UI applies a reply only to the session and state it was asked for
(`frontend/src/actions.ts`).

**Nothing machine-specific in the tree.** `tests/test_no_private_paths.py` fails on any tracked file that holds a home
folder or a per-user temp folder. A maintainer can also keep a plain-text list of words that must never appear in a
public file (one per line, `#` for comments, `!<path>` to leave out a folder that is never published) in a file outside
the repository and name it in `CHATLMP_PRIVATE_WORDS`: the same test then checks every tracked file against it, and
the market packages' suites read the same variable for their own files. Unset, that check is skipped.

## How the suite sandboxes data

The app binds `config.DATA`, and every path derived from it, when a module is imported, so a test cannot redirect
them with a `setenv`. `tests/conftest.py` therefore points `CHATLMP_DATA` at a per-session overlay of the real
data directory before anything imports `chatlmp`. The machinery is the importable `chatlmp.testing` package
(`sandbox.py`: the overlay and the leak guard; `pytest_plugin.py`: the hooks, the `cases` and `plugins` markers and the
fixtures), so a plug-in package's own suite gets the same sandbox ([below](#plug-in-packages-tests)). The overlay lives in the git-ignored `.test-sandbox/` of the
checkout (`CHATLMP_TEST_ROOT` moves it), not in `$TMPDIR`: macOS's dirhelper deletes files there that nobody has
accessed for three days, every night, and a clone keeps its source's dates, so a run across the sweep used to lose its
cases. A session is removed when the run ends, and the next run removes any that a killed run left behind. In the
overlay, the directories the app writes are real directories: the core's (`uploads`, `runs`, `cache`, `snapshots`,
`timeseries`: `chatlmp.testing.sandbox.OVERLAY`) and each installed plug-in's (its sandbox extension,
[below](#plug-in-packages-tests)). `uploads` and `runs` start empty, and the others are copy-on-write APFS clones
(`cp -c`), so caches stay warm and nothing written reaches the shared copy. Everything else is cloned as well, except
an entry a plug-in marks `farm`, for a cache too large to clone file by file: a directory of links to its finished
entries (those with a `done` marker), with an unfinished one left out, so it is rebuilt in the session. A clone that
fails, because another process deleted a file under it, is retried and then stops the run with `cp`'s error, and links
a clone carried into the real data are re-pointed at the overlay's copy. Off macOS, read-only entries are symlinked
and written ones copied. The sandbox also gives `CHATLMP_AGENT_DATA` a fresh session directory, and a plug-in's
extension can point its own stores into the session the same way. Subprocesses inherit all of this; the `env` fixture
adds two workers and no preload for an agent-style CLI or MCP process. When the session finishes, a leak guard fails
the run, naming every path, if anything under the real data directory or a real store a plug-in has it watch was
written while it ran (its mtime or ctime is newer, so an overwrite that restores an old mtime counts; a directory in
the list changed its entries). The guard skips a run of only e2e tests, whose dev servers own their own data
directory. If another process wrote the files, re-run, or start that one run with `CHATLMP_LEAK_GUARD=0`; the setting
is read once, at the start, so no test can switch the guard off. `tests/test_sandbox.py` holds all of this. The
conftest also pins `scripts/dev`'s ports and the API guard's extra
origins to their defaults (`CHATLMP_API_PORT`, `CHATLMP_UI_PORT`, `CHATLMP_ALLOWED_ORIGINS`), so a
developer's own settings, in the shell or the settings file, cannot fail the guard tests; `CHATLMP_UI_URL` stays,
for the e2e smoke. Only the conftest sets the session's environment: a
test module that needs a setting of its own (`CHATLMP_WORKERS=2` to exercise the worker pool, say) sets it in a
fixture that puts it back, never at import, where it would hold for every module collected after it
(`tests/test_suite_hygiene.py`).

### Plug-in packages' tests

A plug-in that writes under the data directory, or keeps a store elsewhere, extends the sandbox with a
`chatlmp.testing.SandboxExtension`, declared in the `chatlmp.sandbox` entry-point group: `overlay` adds rows to the
overlay table (relative path → `read`, `write`, `fresh`, `farm` or `skip`), and `prepare(sandbox)` runs once the
overlay is built and before the session's environment is set, so it can read where the real store is, have the leak
guard watch it (`sandbox.watch(path, name)`; the tests that read the real store itself find it as
`sandbox.real[name]`), link a large read-only input in (`sandbox.link_farm`), and return the variables that point its
store into the session. Every installed extension applies, whatever `CHATLMP_PLUGINS` loads, and one path given two
modes stops the run. For a package `chatlmp_pjm`:

```toml
[project.entry-points."chatlmp.sandbox"]
pjm = "chatlmp_pjm.testing:SANDBOX"
```

```python
# chatlmp_pjm/testing.py: imports nothing that binds a path
from chatlmp.testing import SandboxExtension

SANDBOX = SandboxExtension("pjm", overlay={"pjm/queue": "fresh", "pjm/cache": "write"})
```

The plug-in's own suite then loads the same plug-in from its top-level `conftest.py`, before anything imports the
app, and gets the overlay, the leak guard, the `cases` and `plugins` markers and the `env`, `texas`, `ieee118` and
`ieee300` fixtures (`tests/test_sandbox.py` runs such a package in a subprocess):

```python
pytest_plugins = ("chatlmp.testing.pytest_plugin",)  # sessions in ./.test-sandbox, or CHATLMP_TEST_ROOT
```

`chatlmp.testing.cases` has the KeyError-safe case checks a test may call itself (`available`, `have`, `need`: a case
no loaded plug-in registers is unavailable, so its tests skip) and the registered plug-in cases (`plugin_cases`,
`market_cases`: a provider's `kind = "market"` declares a case with no network). `chatlmp.testing.names` is the
earlier-name check, which each repository runs over its own files with its own allowlist.

**Where each suite runs.** The core's suite is `tests/`, and `uv run pytest` at the repository root runs it in the
root's environment, which installs the core's components and no plug-in. A plug-in package's suite lives in the
package and runs from the package's own project, whose environment installs the plug-in beside the core (the core as a
path dependency, say), with `chatlmp.testing` giving it the sandbox, the leak guard and its `SandboxExtension`:

```
uv run --project path/to/plugin pytest path/to/plugin/tests     # the plug-in's suite, in its own environment
```

No file under `tests/` imports a module of an installed plug-in or carries a `plugins` marker
(`tests/test_suite_hygiene.py` holds it), so the core's suite needs no plug-in to collect or to run: a test of the
core that needs a plug-in goes in that plug-in's suite. In an environment that has a plug-in installed,
`CHATLMP_PLUGINS=` (empty) loads none, so `CHATLMP_PLUGINS= uv run pytest tests` runs the core's suite on the core
alone there too.

## The agent hardening suites

An agent drives Chat LMP through the CLI and MCP, often with several calls in flight and from several processes. Five
suites, marked `hardening`, hold the agent contract ([agents.md](agents.md), "Output conventions") under those
conditions, with real CLI and MCP server processes on IEEE 118:

| Suite | What it does | What it checks |
|---|---|---|
| `tests/test_agent_stress.py` | three MCP servers and twelve CLI processes on one store, released together: edit appends, snapshot save and show, solves, one N-1 sweep submitted from five processes; then, with its runner held as the last scenario starts, job status and cancels from every process; then resumes from every process | every edit applied is in the edits file exactly once; every status and cancel met the sweep running, the cancel cut that last scenario short (the job reads cancelled, its result partial with that scenario under `cancelled`), and the resume solved only it, to a whole result; every JSON file in the store parses and the runs index lists exactly its run folders and snapshots; every CLI call printed one JSON document with a documented exit code; every MCP request got exactly one reply, on a stream that carried nothing else; nothing outside the box was written (a stamp file and `find -newer`) |
| `tests/test_agent_crash.py` | a job runner SIGKILLed mid-sweep, between writing its result and recording its state, while it merges a sweep's scenario table, and mid-rename of `job.json`; a foreground job's CLI process too | no job reads `done` until its result is complete; the dead runner reads `lost`; `jobs resume` solves exactly the missing scenarios, to the uninterrupted run's result; nothing the crash left (locks, temp files, unmerged parts) wedges or corrupts a later call |
| `tests/test_agent_identity.py` | the same request in fresh CLI processes and an MCP server; a snapshot saved in one process and opened in another; a snapshot of an API-imported upload opened from the CLI | the same run id and a cache hit; the snapshot opens unchanged, on the same case fingerprint |
| `tests/test_agent_mcp_load.py` | the tool lists of a fresh server; every tool's error paths in one burst; the first calls of a fresh server arriving mid-import | the lists are `docs/reference/mcp-tools.json`, entry for entry; each error is structured (`code`, `message`, `fix`) and the server lives; the first calls succeed |
| `tests/test_agent_cli_fuzz.py` | a seeded generator builds calls from each command's own input model: malformed, over-long and path-like ids, unicode, negative and huge numbers, `nan` and `inf`, missing, unreadable and malformed files, wrong types, unknown and repeated flags; 500 in process, 40 as processes | one JSON document, a documented exit code (never 1), no traceback, nothing written outside the box; every edge it once found is a regression test |

`tests/agent_procs.py` holds what they share: a `Box` (an agent store and a working directory of its own, beside the
session's sandboxed data directory, with the API and UI ports pointed at a closed port so no call
reaches a running server), the CLI and MCP output contracts, the store audit and the stamp. Nothing in them waits on
timing: processes that must overlap are released at a barrier (each CLI process waits on a go file after its imports;
an MCP server's calls go out in one write), and a runner is stopped at a named point by the test-only hooks below, so
the kill always lands there.

`uv run pytest` runs them, and so does CI, as the `agent hardening` job. On their own they take about two minutes
on an idle 16-core development machine (114 s of wall time, 143 CPU-seconds, measured 2026-10-27) and longer under
load. They run nearly serially, so a CI runner's slower cores add straight to that: expect roughly three to four
minutes for the step there, inside its 8-minute limit (its `--durations=15` lists the slowest tests).
`uv run pytest -m hardening` runs only them, and `uv run pytest -m "not hardening"` (or `-m "not slow and not hardening"`)
leaves them out of a quick loop. A new test there must pass 20 consecutive runs; there is no `pytest-repeat`, so loop:

```
for i in $(seq 20); do uv run pytest -m hardening -q || break; done
```

**The test-only hooks** (`packages/solver/src/chatlmp/base/testhooks.py`, also `chatlmp.agent.testhooks`). Off unless `CHATLMP_TEST_HOOKS` names a JSON file
`{"dir", "main", "pause": {point: n}, "delay": {point: seconds}, "owner", "pause_s"}`: in a process started as
`python -m <main>` (never a worker-pool process), the n-th time it reaches a `pause` point it writes `<dir>/<point>`
(its pid) and waits for `<dir>/<point>.go` or a kill. A pause never outlives its test, since a detached runner would
otherwise wait forever: it exits (status 75) once `dir` is gone, once the `owner` pid is gone (`Box.hook` in
`tests/agent_procs.py` writes the test's own), or after `pause_s` (900 s by default; `tests/test_agent_testhooks.py`).
Every time it reaches a `delay` point it sleeps, which widens a read-modify-write's
window. The points are `store.replace.<file name>` (a whole write, between its temp file and the rename),
`jobs.result-written` (the result written, its state not yet recorded), and in a sweep `sweep.took` (each chunk
taken), `sweep.scenario` (a scenario about to solve, in the process that solves it), `sweep.flushed` (a part
written), `sweep.consolidating` and `sweep.consolidated` (the merged scenario table written, then in place). Never set
the variable outside a test: `chatlmp doctor` lists it among its problems while it is set, whether by the
environment, the settings file or its earlier name.

## The e2e sandbox

The browser smoke test (`tests/e2e/smoke.py`, `uv run pytest -m e2e`) drives dev servers that own their data
directory, so the leak guard above cannot see what they write: it uploads a case and a time-series inputs file and
runs an agent's sweep and tune, and an extension's steps ([below](#smoke-segments)) may write their plug-in's own
state. Run those servers on a sandbox:

```
uv run python tests/e2e/sandbox.py make .test-sandbox/e2e     # prints the exports below
export CHATLMP_DATA=$PWD/.test-sandbox/e2e/data CHATLMP_AGENT_DATA=$PWD/.test-sandbox/e2e/data
scripts/dev                                                    # then, in another shell:
uv run python tests/e2e/smoke.py --quick
```

`make` clones the app's data directory (`--from` names another) into `<dir>/data`: every entry is a copy-on-write
APFS clone (`cp -c`; a copy off macOS), never a link, because a write through a link lands in the shared copy;
`uploads` and `runs` start empty, as does each installed plug-in's state, and `<dir>/sandbox.json` names the source.
Keep the sandbox in the git-ignored `.test-sandbox/`, not in `$TMPDIR` (see above), and give each checkout its own
ports (`CHATLMP_API_PORT`, `CHATLMP_UI_PORT`, `CHATLMP_UI_URL`).

What `make` starts empty, what it keeps and which variables it prints come from the app, with every installed
plug-in's part (`plugins.layout()`, also `GET /api/agent`'s `sandbox`): the core's `uploads` and `runs`, and each
plug-in's `Plugin.state` (a `chatlmp.plugins.State`): the directories it starts empty (`fresh`), the entries below
them it clones all the same (`keep`: inputs, not state), and the variable that points each store of its own into the
sandbox (`env`), which `make` prints as one more export. The layout, and the stores the checks below protect, come
from the plug-ins installed where `make` and the smoke test run, so with a plug-in, run both in the environment the
servers run in: a store is sandboxed and protected only where its plug-in is installed.

Before it opens a browser, the smoke test asks the API where it keeps state (`GET /api/agent`: `stores` names the
keys, the data directory, its agents' runs and each plug-in's own stores, from its `agent_info`), and runs only on proof
that they are a sandbox:
- the data directory is one `make` built (the `sandbox.json` beside it names it), or one you name as disposable in
  `CHATLMP_E2E_SANDBOX` (`os.pathsep`-separated; a CI runner's fresh directory, say);
- every other store is inside that sandbox;
- nothing in them links out of the sandbox, and no file in them has a second hard link (a write through either lands
  somewhere else);
- and, as a second check, none of them is or lies inside a protected directory: the real stores, that is each store
  the app resolves with `CHATLMP_DATA`, `CHATLMP_AGENT_DATA` and every plug-in store's variable unset (so through the
  per-user settings file, docs/data.md, which is where the real data is named; the default settings file is read even
  when the shell turned it off), and the platform's per-user data directory; a sandbox's source; and every path in
  `CHATLMP_SHARED_DATA` (`os.pathsep`-separated).

Otherwise it stops with the reasons. So real data in a place the app does not use by default, exported in
`CHATLMP_DATA`, is refused too: it is not a sandbox. When the run ends, every path under a protected directory
written while it ran (mtime or ctime) is listed in `smoke.json` (`shared_data_written`) and fails the run; a run that
raises prints them on its way out. `CHATLMP_LEAK_GUARD=0` skips that after-run check when another process wrote
them; the checks before the run always apply. `uv run python tests/e2e/sandbox.py check` shows what the running
servers use and whether a run may drive them. `tests/test_e2e_sandbox.py` holds this.

## Smoke segments

The smoke test is a registry of steps in segments (`tests/e2e/smoke.py`, "the segment registry"), so a plug-in package
brings its own browser checks beside the core's instead of editing the harness. A **step** is one check of the run
(the shell, Texas2k's tools in one theme, Open case…): its place in the run (`order`, among every owner's steps), the
single-run flags that select it (`--runs`, `--races`, `--imports`, …), whether `--quick` runs it, a **data gate** and
its own value checks. A **segment** is what one shard runs on a fresh browser: a `weight` for the shard plan and the
worker pool it needs (`workers`: a count reserved for it, or `"rest"`, the spare budget, for the heaviest pool user).

- **The gate** names why a step cannot run on the server under test (its case is not built, its data is absent, the
  UI under test has no such tool or page) or nothing. A gated step is skipped and listed in `smoke.json`'s `skipped`,
  never failed, and `check_full` applies none of its checks; a step that ran (or crashed) is checked, so a key it
  should have recorded and did not is reported.
- **Extensions.** `CHATLMP_E2E_EXT` names them, `os.pathsep`-separated, loaded in order after the core (a path listed
  twice loads once): each a directory holding `smoke_ext.py`, or a `.py` file. Unset or empty, none loads and the run
  is the core's steps alone; set it to run a plug-in package's steps beside them. The module imports
  the harness as `smoke` and has a `register(registry)` that calls `registry.segment(name, weight, workers=…)`,
  `registry.step(name, run, segment=…, order=…, modes=…, quick=…, gate=…, checks=…)` (a step may join a core segment,
  or another extension's loaded before it), `registry.viewport(order, case=…, tool=…, view=…, gate=…)` (a top-bar
  layout row) and `registry.welcome_section(order, title, gate=…)` (a section the welcome view shows before
  "Start here"); `NAME` names it in messages (default: the directory's name).
- **One name, one owner.** A segment or step two owners register stops the run (exit 2) with a message naming both,
  as do an unknown mode, a step joining a segment nothing registered and a source without `smoke_ext.py`.
- **The plan.** `smoke.py --plan n` prints each shard's segments; `--workers T` adds each shard's pool out of `T` as the
  second field, which `tests/e2e/run_sharded.sh` reads, so the script names no segment. A shard records the
  extensions it loaded and `--merge` reports a shard that loaded others.

```
uv run python tests/e2e/smoke.py --plan 3                                  # the core's segments alone
CHATLMP_E2E_EXT=/path/to/a:/path/to/b uv run python tests/e2e/smoke.py ... # several extensions, in this order
```

`tests/test_e2e_segments.py` holds these rules with the test-only extensions in `tests/fixtures/e2e-ext/`.
