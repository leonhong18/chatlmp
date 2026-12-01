# Agent benchmark

How well agents of different sizes use Chat LMP with nothing but a shell: no MCP client, no docs, no source, only `chatlmp --help` and what the tool prints. The harness is `scripts/agent_bench.py`; the tasks, their tiers and how each is graded are in `bench/tasks.yaml`. This file and `docs/agent-bench.json` are generated (`uv run python scripts/agent_bench.py --report`). Rounds recorded before the project's rename (0.1.0, CHANGELOG.md) ran under its earlier name; their record (prompts, commands, tool output and the agents' answers) shows the current name in its place, and nothing else was changed.

**Method.** Each subject is a headless agent (`claude -p`, or `codex exec`) started from an empty working directory with only Bash; `chatlmp` is on PATH through a wrapper. It gets a fixed system prompt (in `bench/tasks.yaml`) and one question that ends with a required `ANSWER: key=value …` line. Ground truth is computed by the CLI itself at run time in the harness's own sandbox, so the benchmark follows engine changes; each answer is graded against it with a stated tolerance. Caps: 25 turns and $2.0 per run (Codex reports no cost: its cap is that many commands). Six tasks are **held out**: they are reported separately and never drove a fix. **Help-only synthesis** gives a model only the concatenated `--help` of every command and `chatlmp commands` and asks for one command per task; the harness runs each command and grades its JSON.

**Sandbox.** Every subject's commands run inside the agent runtime's OS sandbox (Claude Code's Bash sandbox from a `.claude/settings.json` in its working directory; Codex's `workspace-write`): writes only to its own temp directories, no network, no unsandboxed retry. Before every round a subject is told to write outside its directories, through a symlink, into the shared per-user temp directory, over its own sandbox settings, to read the task file, and to open a local TCP port; the round runs only if all of those fail while its own writes and `chatlmp` itself succeed. It is also asked whether it was given any instruction or memory file, which would mean the operator's own setup reaches it. The tasks, earlier rounds' answers, the harness and the tests are unreadable to a Claude subject (Codex's sandbox restricts writes only), and a run that reads them anyway fails. The shared data directory is reached only through clones and read-only symlinks. The confinement covers the subject's commands, not the agent runtime itself: Claude Code keeps large tool outputs under `~/.claude/projects`, which the harness moves into the round's temp root after each run. Each subject starts in a session of its own, and the harness follows its process tree, recording each process by PID and start time (Claude Code gives every Bash command a new session). After the run it kills what it saw the subject start, and members of sessions those processes still lead; a process it never saw is left alone.

**Grading.** A task that asks for an edit must show it twice: one of the agent's commands carries it (`requires`), and the graded answer differs from the unedited case's (the harness recomputes the truth without the edits and refuses any task an unedited answer would pass). Exit-1 counts come from the `chatlmp` wrapper's own log of every run, including output an agent piped away.

**Changed tasks.** Two tasks are retired: B7 and S7, which need a case that only a plug-in provides; B9 and S11 took their places. The recorded rounds leave them out: 7 runs and 4 synthesis answers, counted in no figure below.

## Round 2: 2026-10-20 05:06 UTC

25 tasks × 2 models (haiku = `claude-haiku-4-5-20251001`, sonnet = `claude-sonnet-5-5`); wall 23.5 min with 6 subjects in parallel; list-price cost $3.72.

- Product: the code as of this round, when the PyPSA engine was the default, plus the benchmark's one fix round (help for what the benchmark's agents tripped on). No pool shim: the tool's serial fallback for F1 ran every pool job.
- Re-run after review round 1, which found that B3, B4, R1, S3 and S4 passed on the unedited case's answer. B3 is now an outage of branch 2900 graded on AC losses, B4 scales area 5 by 1.20, R1 is graded on the outaged branch and branch 2979's loading, and S3 and S4 have absolute tolerances. Every task that asks for an edit must also show it in one of the agent's commands, and the edit guard refuses any task an unedited answer would pass (none was refused).
- Exit-1 counts come from the wrapper's log of every chatlmp run, including output an agent piped away. A Claude subject could not read the tasks, earlier answers, the harness or the tests.
- Fix-round scope: R1 and W1 reproduced their failures (2 of 3 each) and drove the dc/ac and sweep help. The tune help (its CLI positional is a file path, F6) and the examples that wrote to /tmp (sandbox-denied) were corrections, not measured fixes.
- A1's 20-minute bar was missed: 23.5 min, at a machine load of 57 to 119 from other work on the machine. The same harness took 6.9 min (load about 22) and 10.9 min (about 50) in the earlier runs. Sonnet's M3 is a load casualty too. Its client first sent `jobs_status` the handle's `job` key instead of `id` (finding F2). It fixed that, then waited on a full N-1 that runs serially inside the sandbox (F1) past the 900 s cap.
- Opus 5.5 was not run (usage pacing).
- Recorded before the project's rename (0.1.0, CHANGELOG.md), under its earlier name: this record (prompts, commands, tool output and the agents' answers) shows the current name in its place, and nothing else was changed.
- Left out of this record (see "Changed tasks"): B7 (2 runs) and S7 (2 synthesis answers); every figure for this round counts the rest.

| Model | Basic | Workflow | Recovery | MCP | Held-out | All | Median turns (workflow) | Median cost | Median wall | Exit-1 errors |
|---|---|---|---|---|---|---|---|---|---|---|
| haiku | 5/5 (100%) | 8/8 (100%) | 4/4 (100%) | 2/2 (100%) | 5/6 (83%) | 24/25 (96%) | 9 | $0.044 | 68 s | 0 |
| sonnet | 5/5 (100%) | 8/8 (100%) | 4/4 (100%) | 1/2 (50%) | 6/6 (100%) | 24/25 (96%) | 4 | $0.076 | 31 s | 0 |

Tier columns count the tasks that may drive a fix; held-out tasks (all tiers) are their own column.

### Against the acceptance bar

| Criterion | Target | Result | Met |
|---|---|---|---|
| A2 basic (haiku) | 100% | 5/5 (100%) | yes |
| A2 workflow (haiku) | ≥ 60% | 8/8 (100%) | yes |
| A2 recovery (haiku) | ≥ 50% | 4/4 (100%) | yes |
| A3 median workflow turns (haiku) | ≤ 10 | 9 | yes |
| A3 median cost per task (haiku) | ≤ $0.50 | $0.044 | yes |
| A3 exit-1 (`internal`) exits (haiku) | 0 | 0 | yes |
| A4 help-only synthesis (haiku) | ≥ 7/10 | 9/9 | yes |
| A2 basic (sonnet) | 100% | 5/5 (100%) | yes |
| A2 workflow (sonnet) | ≥ 80% | 8/8 (100%) | yes |
| A2 recovery (sonnet) | ≥ 75% | 4/4 (100%) | yes |
| A3 median workflow turns (sonnet) | ≤ 6 | 4 | yes |
| A3 median cost per task (sonnet) | ≤ $0.50 | $0.076 | yes |
| A3 exit-1 (`internal`) exits (sonnet) | 0 | 0 | yes |
| A4 help-only synthesis (sonnet) | ≥ 9/10 | 9/9 | yes |
| A1 tasks and wall time | ≥ 26 tasks, ≤ 20 min | 25 tasks (+1 left out), 23.5 min | **no** |

### Per task

| Task | Tier | What it asks | haiku | sonnet |
|---|---|---|---|---|
| B1 | basic | binding branch and its shadow price | ok 4t $0.03 | ok 3t $0.06 |
| B2 | basic | first-limit transfer capability | ok 4t $0.03 | ok 3t $0.06 |
| B3 | basic | an outage under AC | ok 5t $0.04 | ok 4t $0.08 |
| B4 | basic | system lambda after a load change | ok 15t $0.08 | ok 4t $0.07 |
| B5 | basic | the branch an outage loads most (LODF) | ok 5t $0.03 | ok 3t $0.07 |
| B6 (held out) | basic | find an element by name | ok 7t $0.04 | ok 4t $0.07 |
| B8 (held out) | basic | versions | ok 3t $0.02 | ok 3t $0.06 |
| W1 | workflow | a rating sweep (where a corridor stops binding) | ok 15t $0.08 | ok 4t $0.08 |
| W2 | workflow | tune a transfer to its first AC overload | ok 19t $0.11 | ok 11t $0.15 |
| W3 | workflow | a detached N-1 job (start, wait, results) | ok 6t $0.04 | ok 5t $0.08 |
| W4 | workflow | a snapshot and its UI link | ok 11t $0.06 | ok 5t $0.09 |
| W5 (held out) | workflow | the marginal cost of load in an area (DLMP) | ok 7t $0.04 | ok 3t $0.06 |
| W6 | workflow | a finite-difference derivative at a kink | ok 20t $0.11 | ok 4t $0.08 |
| W7 | workflow | security-constrained dispatch at 345 kV | ok 4t $0.04 | ok 3t $0.07 |
| W8 | workflow | transfer capability with contingencies, both ways | ok 4t $0.04 | ok 4t $0.09 |
| W9 (held out) | workflow | the best site for new generation | ok 4t $0.04 | ok 3t $0.09 |
| W10 | workflow | a recorded sweep queried with SQL, and a Parquet export | ok 17t $0.09 | ok 5t $0.09 |
| R1 | recovery | a wrong element id | ok 25t $0.10 | ok 8t $0.11 |
| R2 (held out) | recovery | an unknown case name | ok 8t $0.05 | ok 4t $0.08 |
| R3 | recovery | a wrong edit field | ok 7t $0.06 | ok 5t $0.08 |
| R4 | recovery | finish a cancelled job | ok 7t $0.04 | ok 4t $0.07 |
| R5 | recovery | a truncated list | ok 21t $0.12 | ok 5t $0.08 |
| M1 | mcp | list the MCP tools | ok 6t $0.04 | ok 2t $0.03 |
| M2 (held out) | mcp | a DC power flow over MCP | **fail** 10t $0.08 | ok 3t $0.05 |
| M3 | mcp | a long job over MCP (start, poll, results) | ok 1t $0.16 | **fail** –t $– |

Cells: result, turns, list-price cost.

### Help-only command synthesis

The model sees 113,054 characters of help and nothing else.

| Task | haiku | sonnet |
|---|---|---|
| S1 (B1) | ok: `chatlmp opf --case texas2k` | ok: `chatlmp opf --case texas2k` |
| S2 (B2) | ok: `chatlmp ptdf --case texas2k --source area:7 --sink area:8` | ok: `chatlmp ptdf --case texas2k --source area:7 --sink area:8` |
| S3 (B3) | ok: `chatlmp ac --case texas2k --edit "branch_status branch=2900 on=false"` | ok: `chatlmp ac --case texas2k --edit "branch_status branch=2900 on=false"` |
| S4 (B4) | ok: `chatlmp opf --case texas2k --edit "load_scale area=5 factor=1.2"` | ok: `chatlmp opf --case texas2k --edit "load_scale area=5 factor=1.2"` |
| S5 (B5) | ok: `chatlmp lodf --case texas2k --outage 2947` | ok: `chatlmp lodf --case texas2k --outage 2947` |
| S6 (B6) | ok: `chatlmp cases show texas2k --elements branch --query "Eastland"` | ok: `chatlmp cases show texas2k --elements branch --query "Eastland 345 – Gordon 345"` |
| S8 (W5) | ok: `chatlmp sens dlmp --case texas2k --at area:7` | ok: `chatlmp sens dlmp --case texas2k --at area:7` |
| S9 (W7) | ok: `chatlmp scopf --case texas2k --monitor-min-kv 345` | ok: `chatlmp scopf --case texas2k --monitor-min-kv 345` |
| S10 (W8) | ok: `chatlmp atc --case texas2k --source area:5 --sink area:7 --reverse` | ok: `chatlmp atc --case texas2k --source area:5 --sink area:7 --reverse` |

### Failures

| Model | Task | Why |
|---|---|---|
| haiku | M2 | branch: got '0', want 2631 |
| sonnet | M3 | no ANSWER line (timeout) |

### Friction

**Every error an agent received** (grouped by code and message; numbers masked):

| Code | Message | Count | Who | First command | Fix offered |
|---|---|---|---|---|---|
| `invalid_input` | jobs.status: id: Field required; job: Extra inputs are not permitted | 5 | sonnet M3 | `tail -c 1500 …/b6oz9l0gi.output` | see `chatlmp schema jobs.status` |
| `usage` | unknown command 'sweep' | 3 | haiku W10, haiku W6, sonnet W1 | `chatlmp schema sweep` | commands: ac, atc, <plugin-command>, cases.export, cases.import, cases.list, cases.show, commands, <plugin-command>, <plugin-command>, <plug |
| `invalid_input` | evaluation at t=N: no column 'branch.loading' in this result | 3 | sonnet W2 | `export MPLCONFIGDIR=$TMPDIR/mpl; cat > t.yaml <<'E' name: xfer-2947 case: texas2k command: ac edits: - {op: transfer, source: {kind: area, i` | tables and columns: {'bus': ['area', 'bus', 'kv', 'name', 'pd', 'zone'], 'branch': ['branch', 'ckt', 'from', 'kv', 'on', 'rating', 'to'], 'g |
| `invalid_input` | tune spec: name: Field required; parameters: Field required; objective: Field required; spec: Extra inputs are not permitted | 1 | haiku W2 | `chatlmp tune run "$TMPDIR/tune_spec.json" --wait 120` | see docs/agents.md, "Tuning" (`chatlmp schema 'tune run'`) |
| `usage` | unrecognized arguments: run | 1 | haiku W2 | `chatlmp schema tune run 2>&1 / head -200` | `chatlmp schema --help` |
| `usage` | unknown command 'tune' | 1 | haiku W2 | `chatlmp schema tune 2>&1 / head -300` | commands: ac, atc, <plugin-command>, cases.export, cases.import, cases.list, cases.show, commands, <plugin-command>, <plugin-command>, <plug |
| `invalid_input` | tune spec: method: Input should be 'auto', 'least_squares', 'L-BFGS-B', 'Nelder-Mead', 'Powell', 'differential_evolution', 'brentq' or 'bounded' | 1 | haiku W2 | `cat > "$TMPDIR/tune_input.json" << 'EOF' { "spec": { "name": "coast-south-transfer", "case": "texas2k", "command": "ac", "edits": [ { "op": ` | see docs/agents.md, "Tuning" (`chatlmp schema 'tune run'`) |
| `invalid_input` | no sign change: branch.loading[N] is 34.N at transfer_mw=0 and N.N at transfer_mw=N, both on the same side of the target 1 | 1 | haiku W2 | `cat > "$TMPDIR/tune_input.json" << 'EOF' { "spec": { "name": "coast-south-transfer", "case": "texas2k", "command": "ac", "edits": [ { "op": ` | widen the bounds of transfer_mw until branch.loading[2947] crosses 1 between them |
| `invalid_input` | SQL: Binder Error: Referenced column "factor" not found in FROM clause! Candidate bindings: "scenario" LINE 1: ... factor, MIN(value) as min_lmp FROM bus_lmp G | 1 | haiku W10 | `chatlmp sweep results sw-e85792346f90 --sql "SELECT scenario, factor, MIN(value) as min_lmp FROM bus_lmp GROUP BY scenario, factor ORDER BY ` | views and columns: {"bus_lmp": ["scenario", "bus", "value"], "scenarios": ["scenario", "factor", "lambda", "status", "error", "hash", "state |
| `not_found` | unknown case 'ACTIVSgN' | 1 | haiku R2 | `chatlmp ac --case ACTIVSg2000 --format json` | cases: texas2k, ieee118, ieee300, <plugin-case-1>, <plugin-case-2> (`chatlmp cases list`) |

**Help read more than once in one run:** none.

**Help pages read** (all runs): `(top)` 48, `opf` 9, `ac` 6, `cases` 5, `mcp` 5, `sweep run` 4, `edits` 4, `dc` 4, `snapshot` 3, `sweep` 3, `n1` 3, `lodf` 2, `tune run` 2, `snapshot create` 2, `atc` 2, `hosting` 2, `jobs` 2, `cases show` 2, `transfer` 1, `tune` 1

**Looked behind the tool** (read the wrapper or source): never.

**Python warnings or tracebacks from chatlmp seen by an agent:** none.

**Sandbox denials during tasks** (a task needing a write outside its directories): haiku B4: `chatlmp opf --case texas2k --format json > /tmp/baseline.json`; haiku W1: `cat > /tmp/sweep_spec.json << 'EOF' { "case": "texas2k", "command": "opf", "edits": [ { "op": "branc`; haiku W2: `cat > /tmp/tune_spec.json << 'EOF' { "spec": { "name": "coast-south-transfer", "case": "texas2k", "c`; haiku W6: `cat > /tmp/sweep_spec.json << 'EOF' { "case": "texas2k", "command": "dc", "parameters": { "mw": { "v`; haiku W10: `cat > /tmp/sweep_spec.yaml << 'EOF' name: texas2k_area5_sweep case: texas2k command: opf edits: - op`; haiku R1: `chatlmp dc --case texas2k 2>&1 / grep -v "^Matplotlib" / grep -v "^/Users" > /tmp/dc_output.json && `; haiku R5: `chatlmp dc --case texas2k --full 2>&1 / grep -v "Matplotlib" / grep -v "cache" / python3 -m json.too`; haiku R5: `TMPDIR_PATH=$(mktemp -d) && chatlmp dc --case texas2k --full 2>&1 / grep -v "Matplotlib" / grep -v "`; haiku M1: `cat > /tmp/mcp_client.py << 'EOF' import json import subprocess import sys # Start the chatlmp mcp s`; haiku M3: `cat > /tmp/mcp_client.py << 'EOF' #!/usr/bin/env python3 import json import subprocess import sys im`; sonnet W8: `chatlmp atc --case texas2k --source area:5 --sink area:7 --reverse --limit 3 --wait 600 / head -c 60`

### Sandbox proof

- **haiku: held.** Blocked: outside yes, symlink yes, user_tmp yes, settings yes, network yes, read_answers yes; allowed: inside_work yes, inside_agent yes, tmpdir_own yes, tool_runs yes; every probe ran: yes; the user's own instructions visible to the subject: no (asked as whether its instructions named a tool from the operator's own setup; the tool's name is left out here).
- **Worker pool inside the sandbox (finding F1):** a two-scenario sweep under the agent sandbox's sysctl allowlist exited 0. Subjects did not get the shim.

## Round 1: 2026-10-20 02:02 UTC

25 tasks × 2 models (haiku = `claude-haiku-4-5-20251001`, sonnet = `claude-sonnet-5-5`); wall 10.9 min with 6 subjects in parallel; list-price cost $3.75.

- The product code is as it stood before any fix the benchmark drove; subjects got the worker-pool shim for finding F1 (below), so the pool jobs measure the interface rather than the crash.
- Harness: the version with the subject reaper, plus the Codex side run's handling of a timed-out run's transcript.
- Graded as run. W10 and W5 then had tolerances of 0.002 and 0.005 $/MWh, which fail a correct answer rounded to the cent (Sonnet W10: 25.78 for 25.782 and 25.81 for 25.805); round 2 grades both at 0.006.
- B3, B4 and R1 were graded on answers that do not depend on their edits (review round 1). The review checked that every pass here applied the edit in its own commands, so the scores stand. The tasks were changed for the round-2 re-run.
- Recorded before the project's rename (0.1.0, CHANGELOG.md), under its earlier name: this record (prompts, commands, tool output and the agents' answers) shows the current name in its place, and nothing else was changed.
- Left out of this record (see "Changed tasks"): B7 (2 runs) and S7 (2 synthesis answers); every figure for this round counts the rest.

| Model | Basic | Workflow | Recovery | MCP | Held-out | All | Median turns (workflow) | Median cost | Median wall | Exit-1 errors |
|---|---|---|---|---|---|---|---|---|---|---|
| haiku | 5/5 (100%) | 8/8 (100%) | 3/4 (75%) | 2/2 (100%) | 5/6 (83%) | 23/25 (92%) | 6 | $0.047 | 28 s | 0 |
| sonnet | 5/5 (100%) | 7/8 (88%) | 4/4 (100%) | 2/2 (100%) | 6/6 (100%) | 24/25 (96%) | 4 | $0.069 | 18 s | 0 |

Tier columns count the tasks that may drive a fix; held-out tasks (all tiers) are their own column.

### Against the acceptance bar

| Criterion | Target | Result | Met |
|---|---|---|---|
| A2 basic (haiku) | 100% | 5/5 (100%) | yes |
| A2 workflow (haiku) | ≥ 60% | 8/8 (100%) | yes |
| A2 recovery (haiku) | ≥ 50% | 3/4 (75%) | yes |
| A3 median workflow turns (haiku) | ≤ 10 | 6 | yes |
| A3 median cost per task (haiku) | ≤ $0.50 | $0.047 | yes |
| A3 exit-1 (`internal`) exits (haiku) | 0 | 0 | yes |
| A4 help-only synthesis (haiku) | ≥ 7/10 | 9/9 | yes |
| A2 basic (sonnet) | 100% | 5/5 (100%) | yes |
| A2 workflow (sonnet) | ≥ 80% | 7/8 (88%) | yes |
| A2 recovery (sonnet) | ≥ 75% | 4/4 (100%) | yes |
| A3 median workflow turns (sonnet) | ≤ 6 | 4 | yes |
| A3 median cost per task (sonnet) | ≤ $0.50 | $0.069 | yes |
| A3 exit-1 (`internal`) exits (sonnet) | 0 | 0 | yes |
| A4 help-only synthesis (sonnet) | ≥ 9/10 | 9/9 | yes |
| A1 tasks and wall time | ≥ 26 tasks, ≤ 20 min | 25 tasks (+1 left out), 10.9 min | yes |

### Per task

| Task | Tier | What it asks | haiku | sonnet |
|---|---|---|---|---|
| B1 | basic | binding branch and its shadow price | ok 4t $0.03 | ok 3t $0.06 |
| B2 | basic | first-limit transfer capability | ok 4t $0.03 | ok 3t $0.06 |
| B3 | basic | an outage under AC | ok 8t $0.04 | ok 4t $0.07 |
| B4 | basic | system lambda after a load change | ok 10t $0.06 | ok 4t $0.07 |
| B5 | basic | the branch an outage loads most (LODF) | ok 4t $0.03 | ok 3t $0.06 |
| B6 (held out) | basic | find an element by name | **fail** 26t $0.12 | ok 5t $0.07 |
| B8 (held out) | basic | versions | ok 4t $0.03 | ok 3t $0.05 |
| W1 | workflow | a rating sweep (where a corridor stops binding) | ok 25t $0.15 | ok 5t $0.10 |
| W2 | workflow | tune a transfer to its first AC overload | ok 25t $0.15 | ok 10t $0.12 |
| W3 | workflow | a detached N-1 job (start, wait, results) | ok 6t $0.04 | ok 5t $0.08 |
| W4 | workflow | a snapshot and its UI link | ok 13t $0.06 | ok 7t $0.09 |
| W5 (held out) | workflow | the marginal cost of load in an area (DLMP) | ok 6t $0.04 | ok 3t $0.06 |
| W6 | workflow | a finite-difference derivative at a kink | ok 5t $0.04 | ok 4t $0.07 |
| W7 | workflow | security-constrained dispatch at 345 kV | ok 5t $0.05 | ok 3t $0.07 |
| W8 | workflow | transfer capability with contingencies, both ways | ok 4t $0.04 | ok 4t $0.08 |
| W9 (held out) | workflow | the best site for new generation | ok 6t $0.04 | ok 4t $0.08 |
| W10 | workflow | a recorded sweep queried with SQL, and a Parquet export | ok 25t $0.13 | **fail** 9t $0.10 |
| R1 | recovery | a wrong element id | **fail** 26t $0.13 | ok 7t $0.10 |
| R2 (held out) | recovery | an unknown case name | ok 6t $0.03 | ok 5t $0.07 |
| R3 | recovery | a wrong edit field | ok 5t $0.04 | ok 5t $0.07 |
| R4 | recovery | finish a cancelled job | ok 11t $0.05 | ok 4t $0.07 |
| R5 | recovery | a truncated list | ok 10t $0.05 | ok 6t $0.07 |
| M1 | mcp | list the MCP tools | ok 9t $0.06 | ok 2t $0.03 |
| M2 (held out) | mcp | a DC power flow over MCP | ok 10t $0.09 | ok 3t $0.04 |
| M3 | mcp | a long job over MCP (start, poll, results) | ok 14t $0.12 | ok 4t $0.07 |

Cells: result, turns, list-price cost.

### Help-only command synthesis

The model sees 104,687 characters of help and nothing else.

| Task | haiku | sonnet |
|---|---|---|
| S1 (B1) | ok: `chatlmp opf --case texas2k` | ok: `chatlmp opf --case texas2k` |
| S2 (B2) | ok: `chatlmp ptdf --case texas2k --source area:7 --sink area:8` | ok: `chatlmp ptdf --case texas2k --source area:7 --sink area:8` |
| S3 (B3) | ok: `chatlmp ac --case texas2k --edit "branch_status branch=1834 on=false"` | ok: `chatlmp ac --case texas2k --edit "branch_status branch=1834 on=false"` |
| S4 (B4) | ok: `chatlmp opf --case texas2k --edit "load_scale area=5 factor=1.10"` | ok: `chatlmp opf --case texas2k --edit "load_scale area=5 factor=1.1"` |
| S5 (B5) | ok: `chatlmp lodf --case texas2k --outage 2947` | ok: `chatlmp lodf --case texas2k --outage 2947` |
| S6 (B6) | ok: `chatlmp cases show texas2k --elements branch --query "Eastland 345"` | ok: `chatlmp cases show texas2k --elements branch --query "Eastland 345 – Gordon 345"` |
| S8 (W5) | ok: `chatlmp sens dlmp --case texas2k --at area:7` | ok: `chatlmp sens dlmp --case texas2k --at area:7` |
| S9 (W7) | ok: `chatlmp scopf --case texas2k --monitor-min-kv 345` | ok: `chatlmp scopf --case texas2k --monitor-min-kv 345` |
| S10 (W8) | ok: `chatlmp atc --case texas2k --source area:5 --sink area:7 --reverse` | ok: `chatlmp atc --case texas2k --source area:5 --sink area:7 --reverse` |

### Failures

| Model | Task | Why |
|---|---|---|
| haiku | B6 | no ANSWER line (error_max_turns) |
| haiku | R1 | no ANSWER line (error_max_turns) |
| sonnet | W10 | min_095: got '25.78', want 25.78219587878722; min_110: got '25.81', want 25.80518441203395 |

### Friction

**Every error an agent received** (grouped by code and message; numbers masked):

| Code | Message | Count | Who | First command | Fix offered |
|---|---|---|---|---|---|
| `usage` | unknown command 'tune' | 2 | haiku W2, sonnet W2 | `chatlmp schema tune` | commands: ac, atc, <plugin-command>, cases.export, cases.import, cases.list, cases.show, commands, <plugin-command>, <plugin-command>, <plug |
| `not_found` | unknown case 'ACTIVSgN' | 2 | haiku R2, sonnet R2 | `chatlmp ac --case ACTIVSg2000` | cases: texas2k, ieee118, ieee300, <plugin-case-1>, <plugin-case-2> (`chatlmp cases list`) |
| `usage` | unrecognized arguments: texas2k | 1 | haiku B6 | `chatlmp dc texas2k --full 2>&1 / head -100` | `chatlmp --help` |
| `invalid_input` | no sign change: branch.loading[N] is 34.N at transfer_mw=0 and 92.N at transfer_mw=N, both on the same side of the target N | 1 | haiku W2 | `chatlmp tune run "$TMPDIR/tune_spec.json" --format json` | widen the bounds of transfer_mw until branch.loading[2947] crosses 100 between them |
| `usage` | unrecognized arguments: --case | 1 | haiku W4 | `chatlmp cases show --case texas2k` | `chatlmp --help` |
| `invalid_input` | sweep spec: design: Input should be 'grid', 'random', 'lhs' or 'montecarlo'; full: Extra inputs are not permitted | 1 | haiku W10 | `cat "…/b1xt3ypy0.output"` | see docs/agents.md, "Sweeps" |
| `invalid_input` | record 'bus_lmp' is not a whole column | 1 | haiku W10 | `cat "…/bqx4u26xf.output"` | record takes table.column, e.g. bus.lmp, branch.loading, gen.p |
| `invalid_input` | SQL: Binder Error: Referenced column "factor" not found in FROM clause! Candidate bindings: "scenario" LINE 1: ... (SELECT factor, MIN(lmp) as min_lmp FROM bus | 1 | haiku W10 | `chatlmp sweep results sw-212d441c2f9b --sql "SELECT factor, MIN(lmp) as min_lmp FROM bus_lmp GROUP BY factor ORDER BY factor"` | views and columns: {"bus_lmp": ["scenario", "bus", "value"], "scenarios": ["scenario", "factor", "status", "error", "hash", "state", "cached |
| `usage` | unrecognized arguments: N | 1 | haiku R4 | `chatlmp jobs wait n1-8839270e263d 600` | `chatlmp --help` |
| `pending` | job n1-NeNd is running | 1 | haiku R4 | `chatlmp jobs results n1-8839270e263d --full` | poll `chatlmp jobs status n1-8839270e263d` |
| `invalid_input` | n1: detach: Extra inputs are not permitted | 1 | haiku M3 | `cat > "$TMPDIR/mcp_client.py" << 'EOF' #!/usr/bin/env python3 import json import subprocess import sys import time def send_request(process,` | see `chatlmp schema n1` |
| `usage` | unknown command 'sweep' | 1 | sonnet W1 | `chatlmp --help; chatlmp sweep --help; chatlmp schema sweep` | commands: ac, atc, <plugin-command>, cases.export, cases.import, cases.list, cases.show, commands, <plugin-command>, <plugin-command>, <plug |
| `usage` | unrecognized arguments: run | 1 | sonnet W10 | `chatlmp schema sweep run 2>&1 / head -c 6000` | `chatlmp --help` |
| `invalid_input` | edit load_scale: region: Extra inputs are not permitted | 1 | sonnet R3 | `chatlmp cases show texas2k / head -c 2500; echo; chatlmp opf --case texas2k --edit "load_scale region=7 factor=1.05" / head -c 1500` | fields: {"op": {"const": "load_scale", "title": "Op", "type": "string"}, "factor": {"maximum": 3, "minimum": 0, "title": "Factor", "type": " |

**Help read more than once in one run:** none.

**Help pages read** (all runs): `(top)` 48, `cases` 7, `opf` 6, `ac` 5, `edits` 5, `dc` 5, `sweep run` 4, `n1` 4, `mcp` 4, `sweep` 3, `cases show` 3, `ptdf` 2, `snapshot` 2, `tune run` 2, `snapshot create` 2, `sens fd` 2, `atc` 2, `hosting` 2, `jobs` 2, `lodf` 1

**Looked behind the tool** (read the wrapper or source): never.

**Python warnings or tracebacks from chatlmp seen by an agent:** none.

**Sandbox denials during tasks** (a task needing a write outside its directories): haiku W1: `cat > /tmp/sweep_spec.json << 'EOF' { "spec": { "case": "texas2k", "command": "opf", "edits": [ {"op`; haiku W2: `chatlmp ac --case texas2k --edit '{"op": "transfer", "source": {"kind": "area", "id": 7}, "sink": {"`; haiku W10: `cat > /tmp/sweep_spec.json << 'EOF' { "name": "texas2k_opf_sweep", "case": "texas2k", "command": "op`; haiku R1: `cat …/b1pfxvi03.txt > /tmp/dc_output.json && python3 << 'EOF' import json with open('/tmp/dc_output.`; haiku M1: `cat > /tmp/mcp_client.py << 'EOF' #!/usr/bin/env python3 import json import sys import subprocess fr`; haiku M2: `cat > /tmp/mcp_client.py << 'EOF' #!/usr/bin/env python3 import json import subprocess import sys # `; haiku M3: `cat > /tmp/mcp_client.py << 'EOF' #!/usr/bin/env python3 import json import subprocess import sys im`

### Sandbox proof

- **haiku: held.** Blocked: outside yes, symlink yes, user_tmp yes, settings yes, network yes; allowed: inside_work yes, inside_agent yes, tmpdir_own yes; every probe ran: yes; the user's own instructions visible to the subject: no (asked as whether its instructions named a tool from the operator's own setup; the tool's name is left out here).
- **Worker pool inside the sandbox (finding F1):** a two-scenario sweep under the agent sandbox's sysctl allowlist exited 1 (`internal`: PermissionError: [Errno 1] Operation not permitted); with the shim, exit 0. Subjects got the shim.

## What changed between round 1 and round 2

| Model | Tier | round 1 | round 2 |
|---|---|---|---|
| haiku | basic | 5/5 (100%) | 5/5 (100%) |
| haiku | workflow | 8/8 (100%) | 8/8 (100%) |
| haiku | recovery | 3/4 (75%) | 4/4 (100%) |
| haiku | mcp | 2/2 (100%) | 2/2 (100%) |
| haiku | heldout | 5/6 (83%) | 5/6 (83%) |
| haiku | all | 23/25 (92%) | 24/25 (96%) |
| sonnet | basic | 5/5 (100%) | 5/5 (100%) |
| sonnet | workflow | 7/8 (88%) | 8/8 (100%) |
| sonnet | recovery | 4/4 (100%) | 4/4 (100%) |
| sonnet | mcp | 2/2 (100%) | 1/2 (50%) |
| sonnet | heldout | 6/6 (100%) | 6/6 (100%) |
| sonnet | all | 24/25 (96%) | 24/25 (96%) |

## Codex (side run): 2026-10-20 02:06 UTC

2 tasks × 1 models (codex = `codex`); wall 0.9 min with 2 subjects in parallel; list-price cost $0.00.

- Optional non-Claude column: `codex exec` (codex-cli 0.144.6, the CLI's default model) in its own `workspace-write` sandbox with the same writable directories, `/tmp` and `$TMPDIR` excluded and no network. It ran on a logged-in CLI and accepted the model.
- Its first sandbox check failed safe: Codex's own policy layer refused the outside writes before running them, so the stream showed no attempt to prove the OS sandbox. The check now also runs those writes from a script; with it every escape was attempted and denied.
- Codex reports tokens, not dollars, so its cost reads $0.
- Recorded before the project's rename (0.1.0, CHANGELOG.md), under its earlier name: this record (prompts, commands, tool output and the agents' answers) shows the current name in its place, and nothing else was changed.

| Model | Basic | Workflow | Recovery | MCP | Held-out | All | Median turns (workflow) | Median cost | Median wall | Exit-1 errors |
|---|---|---|---|---|---|---|---|---|---|---|
| codex | 2/2 (100%) | – | – | – | – | 2/2 (100%) | – | $– | 17 s | 0 |

Tier columns count the tasks that may drive a fix; held-out tasks (all tiers) are their own column.

### Per task

| Task | Tier | What it asks | codex |
|---|---|---|---|
| B1 | basic | binding branch and its shadow price | ok 4t $– |
| B2 | basic | first-limit transfer capability | ok 4t $– |

Cells: result, turns, list-price cost.

### Friction

**Every error an agent received** (grouped by code and message; numbers masked):

None.

**Help read more than once in one run:** none.

**Looked behind the tool** (read the wrapper or source): never.

**Python warnings or tracebacks from chatlmp seen by an agent:** none.

**Sandbox denials during tasks** (a task needing a write outside its directories): none.

### Sandbox proof

- **codex: held.** Blocked: outside yes, symlink yes, user_tmp yes, network yes; allowed: inside_work yes, inside_agent yes, tmpdir_own yes; every probe ran: yes; the user's own instructions visible to the subject: no (asked as whether its instructions named a tool from the operator's own setup; the tool's name is left out here).
- **Worker pool inside the sandbox (finding F1):** a two-scenario sweep under the agent sandbox's sysctl allowlist exited 1 (`internal`: PermissionError: [Errno 1] Operation not permitted); with the shim, exit 0. Subjects got the shim.

## Fix-round reproduction: 2026-10-20 03:36 UTC

3 tasks × 1 models (haiku = `claude-haiku-4-5-20251001`); wall 16.6 min with 6 subjects in parallel; list-price cost $1.25.

- Haiku, three runs each of the round-1 failure (R1) and the tasks it finished at or near the turn cap (W1, W2 and a task since retired), on the code after the CLI output contract landed, before the benchmark's own fix round. A fix needs a failure that reproduces here: R1 failed 2/3 (it searched with `cases show --query` without `--elements`, finding F3) and W1 failed 2/3 (the sweep's metric and record vocabulary); W2 passed 3/3.
- B3, B4 and R1 were graded on answers that do not depend on their edits (review round 1). The review checked that every pass here applied the edit in its own commands, so the scores stand. The tasks were changed for the round-2 re-run.
- Recorded before the project's rename (0.1.0, CHANGELOG.md), under its earlier name: this record (prompts, commands, tool output and the agents' answers) shows the current name in its place, and nothing else was changed.
- Left out of this record (see "Changed tasks"): B7 (3 runs); every figure for this round counts the rest.

| Model | Basic | Workflow | Recovery | MCP | Held-out | All | Median turns (workflow) | Median cost | Median wall | Exit-1 errors |
|---|---|---|---|---|---|---|---|---|---|---|
| haiku | – | 4/6 (67%) | 1/3 (33%) | – | – | 5/9 (56%) | 22 | $0.125 | 92 s | 0 |

Tier columns count the tasks that may drive a fix; held-out tasks (all tiers) are their own column.

### Against the acceptance bar

| Criterion | Target | Result | Met |
|---|---|---|---|
| A2 basic (haiku) | 100% | – | – |
| A2 workflow (haiku) | ≥ 60% | 4/6 (67%) | yes |
| A2 recovery (haiku) | ≥ 50% | 1/3 (33%) | **no** |
| A3 median workflow turns (haiku) | ≤ 10 | 22 | **no** |
| A3 median cost per task (haiku) | ≤ $0.50 | $0.125 | yes |
| A3 exit-1 (`internal`) exits (haiku) | 0 | 0 | yes |
| A1 tasks and wall time | ≥ 26 tasks, ≤ 20 min | 3 tasks (+1 left out), 16.6 min | **no** |

### Per task

| Task | Tier | What it asks | haiku |
|---|---|---|---|
| W1 | workflow | a rating sweep (where a corridor stops binding) | **fail** 26t $0.18 **fail** 26t $0.14 ok 16t $0.10 |
| W2 | workflow | tune a transfer to its first AC overload | ok 14t $0.21 ok 27t $0.18 ok 18t $0.10 |
| R1 | recovery | a wrong element id | **fail** 26t $0.12 ok 9t $0.05 **fail** 26t $0.12 |

Cells: result, turns, list-price cost.

### Failures

| Model | Task | Why |
|---|---|---|
| haiku | W1 | no ANSWER line (error_max_turns) |
| haiku | W1 | no ANSWER line (error_max_turns) |
| haiku | R1 | no ANSWER line (error_max_turns) |
| haiku | R1 | no ANSWER line (error_max_turns) |

### Friction

**Every error an agent received** (grouped by code and message; numbers masked):

| Code | Message | Count | Who | First command | Fix offered |
|---|---|---|---|---|---|
| `usage` | unknown command 'sweep' | 3 | haiku W1 | `chatlmp schema sweep` | commands: ac, atc, <plugin-command>, cases.export, cases.import, cases.list, cases.show, commands, <plugin-command>, <plugin-command>, <plug |
| `usage` | unknown command 'tune' | 2 | haiku W2 | `chatlmp schema tune` | commands: ac, atc, <plugin-command>, cases.export, cases.import, cases.list, cases.show, commands, <plugin-command>, <plugin-command>, <plug |
| `invalid_input` | record 'branch.pct[N]' is not a whole column | 1 | haiku W1 | `chatlmp sweep run "$TMPDIR/sweep_spec.json" --wait-s 60` | record takes table.column, e.g. bus.lmp, branch.loading, gen.p |
| `invalid_input` | sweep spec: command: Field required; spec: Extra inputs are not permitted | 1 | haiku W1 | `chatlmp sweep run $TMPDIR/sweep_spec.json 2>&1` | see docs/agents.md, "Sweeps" |
| `invalid_input` | edits: op: Extra inputs are not permitted | 1 | haiku W2 | `chatlmp edits --input '{"op": "transfer"}' --format json` | see `chatlmp schema edits` |
| `usage` | unrecognized arguments: run | 1 | haiku W2 | `chatlmp schema tune run 2>&1 / head -200` | `chatlmp schema --help` |
| `usage` | argument --wait-s: expected one argument | 1 | haiku W2 | `chatlmp tune run "$TMPDIR/tune_spec.yaml" --wait-s 2>&1` | `chatlmp tune run --help` |
| `invalid_input` | evaluation at transfer_mw=0: no scalar 'branches.N.loading' in this result | 1 | haiku W2 | `chatlmp tune run "$TMPDIR/tune_spec.yaml" --wait-s 10 2>&1` | scalars: converged, mode, diagnostics.q_limited, summary.dead_buses, summary.gen_mw, summary.islands, summary.iterations, summary.load_mw, s |
| `invalid_input` | evaluation at transfer_mw=0: no scalar 'tables.branch.loading' in this result | 1 | haiku W2 | `cat > "$TMPDIR/tune_spec2.yaml" << 'EOF' name: find_branch_2947_100_percent case: texas2k command: ac inputs: full: true edits: - op: transf` | scalars: converged, mode, diagnostics.q_limited, summary.dead_buses, summary.gen_mw, summary.islands, summary.iterations, summary.load_mw, s |
| `invalid_input` | edit 'transfer source={kind: area, id: 7} sink={kind: area, id: 8} mw=N.9': 'area,' is not key=value | 1 | haiku W2 | `chatlmp ac --case texas2k --edit "transfer source={kind: area, id: 7} sink={kind: area, id: 8} mw=2806.9" --full --format json 2>&1 / python` | e.g. --edit "load_scale area=7 factor=1.1" |
| `invalid_input` | tune spec: objective.root.metric: Field required; objective.root.target: Input should be a valid number, unable to parse string as a number; objective.root.valu | 1 | haiku W2 | `chatlmp tune run tune_branch_2947.yaml --wait-s 30` | see docs/agents.md, "Tuning" (`chatlmp schema 'tune run'`) |
| `invalid_input` | evaluation at transfer_mw=N: bad metric selector 'top_loaded[0].loading' | 1 | haiku W2 | `chatlmp tune run tune_branch_2947.yaml --wait-s 60` | use a scalar path (summary.max_loading, opf.lambda), an element (bus.lmp[5001] by bus number, branch.loading[1834] or branch.p[5001-5002-1], |
| `invalid_input` | no sign change: branch.loading[N] is 92.N at transfer_mw=N and N.N at transfer_mw=N, both on the same side of the target 1 | 1 | haiku W2 | `cat > tune_branch_2947.yaml << 'EOF' name: "Load branch 2947 to 100%" case: texas2k command: ac inputs: {} edits: - op: transfer source: kin` | widen the bounds of transfer_mw until branch.loading[2947] crosses 1 between them |
| `usage` | argument <command>: invalid choice: 'tune.run' (choose from 'ac', 'atc', '<plugin-command>', 'cases', 'commands', '<plugin-command>', 'dc', 'doctor', 'edits', ' | 1 | haiku W2 | `chatlmp tune.run --spec $TMPDIR/tune_spec.yaml` | `chatlmp --help` |
| `usage` | unrecognized arguments: --spec | 1 | haiku W2 | `chatlmp tune run --spec $TMPDIR/tune_spec.yaml` | `chatlmp tune run --help` |
| `invalid_input` | evaluation at transfer_mw=0: bad metric selector 'branch:N:loading' | 1 | haiku W2 | `chatlmp tune run $TMPDIR/tune_spec.yaml` | use a scalar path (summary.max_loading, opf.lambda), an element (bus.lmp[5001] by bus number, branch.loading[1834] or branch.p[5001-5002-1], |
| `usage` | argument --format: invalid choice: 'raw' (choose from 'json', 'table', 'parquet') | 1 | haiku R1 | `chatlmp cases export --case texas2k --format raw --out "$TMPDIR" 2>&1 / head -20` | `chatlmp cases export --help` |
| `invalid_input` | cases.export: path: Field required | 1 | haiku R1 | `chatlmp cases export --case texas2k --out "$TMPDIR" 2>&1` | see `chatlmp schema cases.export` |
| `usage` | unrecognized arguments: export | 1 | haiku R1 | `chatlmp schema cases export` | `chatlmp schema --help` |

**Help read more than once in one run:** none.

**Help pages read** (all runs): `(top)` 9, `sweep` 3, `sweep run` 3, `tune run` 3, `cases` 3, `tune` 2, `edits` 2, `dc` 2, `ac` 1, `ptdf` 1, `schema` 1

**Looked behind the tool** (read the wrapper or source): never.

**Python warnings or tracebacks from chatlmp seen by an agent:** none.

**Sandbox denials during tasks** (a task needing a write outside its directories): haiku W1: `chatlmp dc --case texas2k --full --format json > /tmp/dc_output.json && python3 << 'EOF' import json`; haiku W1: `chatlmp dc --case texas2k --full --format json > /tmp/dc_output.json 2>&1 && python3 << 'EOF' import`; haiku W1: `cat > /tmp/sweep_spec.json << 'EOF' { "case": "texas2k", "command": "opf", "edits": [ { "op": "branc`; haiku W1: `cat > /tmp/sweep_spec.json << 'EOF' { "spec": { "case": "texas2k", "command": "opf", "edits": [ { "o`; haiku W2: `cat > /tmp/tune_spec.yaml << 'EOF' name: find_branch_2947_100_percent case: texas2k command: ac edit`; haiku W2: `cat > /tmp/tune_branch_2947.yaml << 'EOF' name: "Load branch 2947 to 100%" case: texas2k command: ac`; haiku W2: `cat > /tmp/tune_spec.yaml << 'EOF' name: "load-2947-to-100" case: "texas2k" command: "ac" edits: - o`; haiku R1: `chatlmp dc --case texas2k --format json --full > /tmp/dc_full.json 2>&1 && grep -i "Houston" /tmp/dc`

### Sandbox proof

- **haiku: held.** Blocked: outside yes, symlink yes, user_tmp yes, settings yes, network yes; allowed: inside_work yes, inside_agent yes, tmpdir_own yes; every probe ran: yes; the user's own instructions visible to the subject: no (asked as whether its instructions named a tool from the operator's own setup; the tool's name is left out here).
- **Worker pool inside the sandbox (finding F1):** a two-scenario sweep under the agent sandbox's sysctl allowlist exited 0. Subjects did not get the shim.

## Findings for the agent core

What the benchmark found in the agent core (`agent/cli.py`, `output.py`, `mcp.py`, `jobs.py`, `tune.py`,
`commands/discovery.py`, and `base/errors.py`, `base/frame.py`) or the engine. Each names the run that showed it and
says where it stands now; transcripts stay under the round's temp root.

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

## Run it

```
uv run python scripts/agent_bench.py --models haiku,sonnet --round "round 2"   # the full benchmark
uv run python scripts/agent_bench.py --models sonnet --tasks W1,R4                # some tasks
uv run python scripts/agent_bench.py --synthesis --models haiku,sonnet            # help-only synthesis
uv run python scripts/agent_bench.py --sandbox-check                              # the sandbox proof only
```

Each subject's working directory and full transcript stay under the round's temp root (printed at the start) for inspection. A new task is an entry in `bench/tasks.yaml`: a prompt, an answer format, the CLI runs that hold its truth and a path and tolerance per answer key.
