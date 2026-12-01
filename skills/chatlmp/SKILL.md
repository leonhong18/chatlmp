---
name: chatlmp
description: Run power-flow, contingency, sensitivity, sweep or tuning analysis on a power network (the Texas2k synthetic grid, the IEEE 118- and 300-bus test cases, or your own imported PSS/E, CIM/CGMES, MATPOWER, PowerWorld AUX or PyPSA model) through the chatlmp CLI or MCP server. Use when asked to solve, trip a line, find a binding constraint, run N-1, sweep a scenario grid, or tune to a target.
---

# Chat LMP

A local-first power-flow studio. Everything below is a shell command (JSON on stdout) and, over MCP, the same
tool with an underscored name (`sweep run` → `sweep_run`). Full reference: `docs/agents.md` in the repo, or
`chatlmp guide` from the shell.

## When to use this skill

The user wants a power-flow or power-market answer on a network case: a solve, an outage's effect, a binding
constraint and its price, a security-constrained dispatch, a transfer or hosting limit, or "what if" over many
scenarios. Not for anything outside 127.0.0.1 or any model marked CEII/confidential.

## Start here

```
chatlmp doctor            # is it installed and is there data? names the fix if not
chatlmp guide             # the model, eight commands with an example, the job pattern, exit codes
chatlmp commands          # every command, one line each
chatlmp cases list        # what's available; every network command names one with --case
```

**The model.** Every command acts on a *target*: `--case <id>`, optionally `--snapshot <id>`, and zero or more
`--edit "<op> key=value …"` (branch outages, rating changes, load scaling, a transfer, a generator's dispatch).
The network never learns: every answer of a network command (`dc`, `ac`, `opf`, `n1`, sweeps, tunes, …) is a real
solve of the edited case. A plug-in's own commands can be other models (estimates or forecasts from data): `chatlmp
guide` names each plug-in and its own guide; read it before quoting such a number. Long work (`n1`, `n11`, `scopf`,
`timeseries`, `atc`, `hosting`, `sweep run`, `tune run`) runs as a job: `--detach` returns an id at once,
`jobs wait <id>` and `jobs results <id>` pick it up later.

## Recipes

1. **Solve and try an outage.**
   `chatlmp opf --case texas2k --format table` for the base case's binding constraint and λ; then
   `chatlmp ac --case texas2k --edit "branch_status branch=1834 on=false"` to see what opening one line does.

2. **Find an element and its rating.**
   `chatlmp cases show texas2k --elements branch --query "345" --limit 5` finds branches by name, kV or
   number, each with its kind, kV and rating; `chatlmp cases show texas2k --elements area` lists the areas
   that `load_scale` and `transfer` edits name.

3. **Full AC N-1, the worst outages first.**
   `chatlmp n1 --case texas2k --detach` prints a job id; `chatlmp jobs wait <id>` then
   `chatlmp jobs results <id> --limit 10` gives the worst outages. `n1` is full AC by default (DC screens
   first); `--ac-top-k` is the older fast-screen fallback only.

4. **A scenario grid, summarized.**
   Write a spec from `chatlmp schema 'sweep run'` (or copy `examples/sweeps/corridor.yaml`), then
   `chatlmp sweep run <spec.yaml>` → `chatlmp sweep summarize <run>` for each metric's spread and its
   slope against each parameter, and `chatlmp sweep results <run> --sql "select …"` for a DuckDB query over
   every scenario's recorded columns.

5. **Tune to a target.**
   `chatlmp tune run examples/tune/first-overload.yaml` finds the exact transfer that first overloads a
   line by bracketing and bisection on real DC solves (`root`); `minimize`/`maximize`/`match` objectives work
   the same way for other questions. Every evaluation is cached, so a restarted tune replays for free.

6. **Hand a result to a person.**
   `chatlmp snapshot create --case texas2k --edit "load_scale area=5 factor=1.1" --label "west +10%"` prints
   a snapshot id and a UI link (`chatlmp ui <id>`) that opens it with the edits in the undo history, if
   `scripts/dev` is running.

7. **Add a unit and see what it does to prices.** `add_gen` (and `add_bus`, `add_branch`, `add_load`, `remove`,
   `set`, and the MCP `edit` tool that wraps them) change the network itself:
   `chatlmp opf --case texas2k --edit "add_gen name=my-ccgt bus=1001 pmax=500 pmin=150 fuel=gas
   cost=24.5"` to re-solve with the new unit in; sweep or tune `pmax` as a `$name` parameter to find the size
   that first relieves (or causes) congestion; `remove gen=my-ccgt` undoes it in one edit;
   `chatlmp edit check --case texas2k --edit "add_gen …"` lists what the edits add and any bus they leave dead,
   before you solve.

## Reading output

JSON on stdout, progress/logs on stderr. `--format table` is for a person; `--full` returns every array instead
of the top `--limit` rows. Errors are `{"error": {"code", "message", "fix"}}` with an exit code that says what
kind (`chatlmp guide` lists them) — read `fix` before retrying. Every solve and every job result carries a
`provenance` block (case, edits, engine fingerprint, whether it came from the cache); the same command, target and
inputs on the same build and data give the same run hash, so asking again returns the cached result. A row that
names an element gives what an edit takes: `bus` its number, `branch` or `gen` its case row, and `key` its name
(prefer the name: it also reaches an element an edit added).

**Repeat the notice.** A result on a case that has a notice carries it as a top-level `notice`: what the case is
and is not (for instance an approximate reconstruction from public data, not endorsed by its sources) and the
licence of its data. Quote it, whole, in any answer that reports that result. An OPF's `status` says when the
dispatch relaxed branch limits at their penalty ("Optimal (3 limits relaxed at penalty)"): its prices then carry
that penalty, so say so; a sweep counts such scenarios as `relaxed`, apart from `ok`.
