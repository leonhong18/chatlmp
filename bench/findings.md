## Findings for the agent core

What the benchmark found in the agent core (`agent/cli.py`, `output.py`, `errors.py`, `frame.py`, `mcp.py`,
`jobs.py`, `tune.py`, `commands/discovery.py`) or the engine. Each names the run that showed it and says where it
stands now; transcripts stay under the round's temp root.

1. **F1: the worker pool inside an agent sandbox** (fixed). CPython's `ProcessPoolExecutor()` reads
   `os.sysconf("SC_SEM_NSEMS_MAX")` first, and macOS Seatbelt (Claude Code's Bash sandbox, Codex's
   `workspace-write`) denies that sysctl with an uncaught `PermissionError`, so every pool job (n1, atc, hosting,
   sweeps, time series) exited 1 `internal` for a sandboxed agent. The tool now falls back to running the tasks
   serially in-process, and the result's `provenance.pool` says so. A faster option: CPython itself carries on when
   the limit is unknown, so wrapping `concurrent.futures.process._check_system_limits` to ignore that
   `PermissionError` keeps the real pool. Round 1's shim did exactly that, and a full Texas2k N-1 ran on 4 workers
   under the sandbox's own sysctl allowlist (`scripts/agent_bench.py`, `POOL_SHIM`). It touches a private CPython
   function, which is the trade-off.
2. **F2: `job` changes type with timing** (`agent/jobs.py`, `results()`). A job handle's `job` is the id string;
   a finished job's result has `job: {id, state, dir, elapsed_s}`. Which one an MCP client gets depends on whether
   the job finished inside `wait_s`, so a client written against one breaks on the other. Haiku's smoke M3 client
   passed the object to `jobs_status`, got `id: Input should be a valid string`, and polled until the 900 s
   timeout. The input name adds to it: the handle names the id `job`, and `jobs_status` takes `id`. Sonnet's
   round-2 M3 client sent `{"job": …}` and got `id: Field required; job: Extra inputs are not permitted`. Suggest
   keeping `job` the id everywhere, moving the details to another key (`job_info`), and accepting `job` as an
   alias of `id`.
3. **F3: `cases show <case> --query X` without `--elements` ignores the query** (`commands/discovery.py`,
   `run_cases_show`). It returns the case summary with no hint. Haiku R1 (round 1, failed at 25 turns) and Haiku
   B6 (held out, failed at 25 turns) both tried it, then dumped `dc --full` and searched the columnar tables by
   hand. It reproduced in the fix-round reproduction: R1 failed 2 of 3 reruns the same way. Suggest searching every
   element kind when `--elements` is absent, or a usage error that names `--elements bus|branch|gen`. The
   benchmark's fix round made the `dc` and `ac` help end with that search as a next step, because every failing run
   read `dc --help`.
4. **F4: `schema` takes only dotted op names.** `schema tune` and `schema sweep` answer `unknown command` with a
   list of every command name, and `schema sweep run` answers `unrecognized arguments: run` (round 1: Haiku and Sonnet W2,
   Sonnet W1, Sonnet W10). Agents use the CLI's own words. Suggest accepting `sweep run` and `sweep_run`, and listing
   a group's subcommands for `schema sweep`.
5. **F5: a positional case gets a generic fix.** `dc texas2k` and `cases show --case texas2k` failed with
   `unrecognized arguments` and `fix: chatlmp --help` (round 1: Haiku B6 and W4). The fix now names the command's
   own help (`chatlmp dc --help`), still not the flag. Suggest a fix naming the flag (`use --case texas2k`) or the
   positional form.
6. **F6: `tune run` took no inline spec on the CLI** (`agent/tune.py`, `load_spec`; fixed). `sweep run '<json>'`
   worked; `tune run '<json>'` failed `internal` (`OSError: File name too long`) in round 1, and later `not_found: no
   tune spec at <cwd>/{…}`. The help said "a file path or the spec object", which then held only for MCP and
   `--input`. `tune run` now takes an inline JSON spec, as `sweep run` does.
7. **F7: help and schemas point at files an agent cannot see.** Field descriptions cite `docs/agents.md` sections
   ("Sweeps", "Metric selectors", in `agent/tune.py`'s `MatchTerm`/`RootTerm` and `agent/sweep.py`), and examples
   cite `examples/…` files. A subject outside the repo (every benchmark subject) can read neither: Haiku W2 ran
   `find /Users -name examples` to look for one. The `scalars:` fix from `frame.py` lists scalars only, so a guess
   like `branches.2947.loading` or `tables.branch.loading` never learns the element form. The fix round gave the
   `sweep run`, `sweep results` and `tune run` help the selector grammar and an inline tune example. The core's
   schema descriptions and that fix could carry the grammar too (`lambda`, `summary.max_loading`,
   `branch.loading[<id>]`, `max(branch.loading)`).
8. **F8: a SCOPF pair did not name the outaged branch** (`agent/commands/scopf.py`, the `pair` table; fixed). The
   engine's pair has `outaged_branches`, but the agent output kept only `contingency` (a label) and
   `contingency_id`, the contingency's position in this run's list. That equals the branch index only while the
   list is every branch in order. Haiku W7 in round 2 added `--contingency-min-kv 345` and reported
   `contingency_id` 720 for the same outage (branch 2953). The pair table now carries `outaged`, the outaged
   branches by name.

**Suggestions for `guide`** (`commands/discovery.py`):
- Lead with finding elements: `cases show <case> --elements branch --query "<name>"`. It was the step the failing
  runs missed (F3). Done since: the guide shows it.
- Say that `schema` takes dotted names (`schema sweep.run`) until F4 lands.
- Say that results are columnar (`tables.branch.loading[i]`, one list per column) and that `--format parquet --out
  DIR` writes them. Haiku spent turns on `jq '.tables.branch[]'` and on hand-written Parquet export (W10). Done
  since: the guide describes `--full` as columns and `--format parquet --out DIR`.
- Say that `/tmp` is not writable in an agent sandbox and `$TMPDIR` is. Half of Haiku's runs first wrote a spec
  to `/tmp`, were denied, and retried under `$TMPDIR`.
