# Contributing to Chat LMP

Thanks for looking at the code. This project welcomes fixes, features and documentation changes; this file covers
the local workflow and what a pull request needs before it can land.

## Development setup

Start with [README.md](README.md) ("Quick start" and "Development"): `scripts/dev` installs the Python (`uv sync`)
and Node (`npm install`) dependencies and brings up the API and the UI — `uv` and Node itself need to already be
installed. `uv sync` on its own makes the same Python environment: the root project installs the core's Python
components (solver, agent layer and server) and no plug-in; the dev servers serve the UI from `frontend/`.
[docs/extending.md](docs/extending.md) covers adding a case, a tool, a view or a lab experiment, and a plug-in package
that adds its own; [docs/architecture.md](docs/architecture.md) has the components (solver, agent layer, server, UI
and docs, each with its own README) and the module map.

## Every fix comes with a test

A pull request that changes behaviour — a bug fix, a new command, a new edit op, a UI tool — adds or updates a test
that fails without the change and passes with it. A fix with no test is treated as unverified and will be asked for
one in review. Tests live under `tests/`, each module one component's (`tests/components.py`); `packages/agent/src/chatlmp/agent/ops.py`'s conformance test
(`tests/test_agent_contract.py`) covers every CLI command and MCP tool automatically once an op is registered, so a
new agent command mostly needs: examples and a `next` step in its help, an output model, a refusal of a market case (a
registered case with no network, with a `fix`) if it is a targeted command, and a row in `args_for` if it needs extra
flags to run. A plug-in package's tests live in that package and run from its own environment
([docs/testing.md](docs/testing.md#plug-in-packages-tests)); no file under `tests/` may need a plug-in.

## Tests never touch real data

The suite sandboxes itself: `tests/conftest.py` points `CHATLMP_DATA` at a per-session overlay before any
`chatlmp` module is imported (paths bind to the data directory at import time, so a test cannot redirect them
later), and a leak guard fails the whole run if anything under the real data directory changed. See
[docs/testing.md](docs/testing.md) for exactly how the overlay is built and what is cloned versus copied.

- Never bypass the sandbox (no `setenv("CHATLMP_DATA", ...)` inside a test, no `CHATLMP_LEAK_GUARD=0` in a
  committed test) to reach the real data directory.
- Never run a command that builds or rebuilds cases in place (a plug-in's build command, say) against the shared data
  directory from a test or a one-off script; point it at a sandbox directory instead.
- If a test needs a plug-in's own store, point that store's variable at a scratch directory rather than writing to the
  real store (a plug-in's `SandboxExtension` does this for its whole suite:
  [docs/testing.md](docs/testing.md#plug-in-packages-tests)).

## Running the checks

```
uv run pytest                          # the core's unit, reference, API and agent tests
uv run pytest tests --component solver # one component's tests, for a quick loop (docs/testing.md)
npm --prefix frontend run typecheck    # TypeScript, if you touched the frontend
uv run playwright install chromium     # once, before the first e2e run
uv run pytest -m e2e                   # browser smoke test (needs `scripts/dev` running separately)
# or, for a single pass with output:
uv run python tests/e2e/smoke.py --quick
```

If you changed a CLI flag, an MCP tool, an HTTP endpoint or a field's description, regenerate the generated
reference docs and commit the result:

```
uv run python scripts/gen_reference.py
```

`tests/test_docs_reference.py` fails while `docs/reference/` is stale, so this is part of making the suite pass, not
a separate step.

## Commits

Stage explicit paths (`git add path/to/file.py path/to/test_file.py`), never `git add -A` or `git add .`. A broad add
is how a generated case file, a local `.env`, or a stray data path ends up in a commit; naming the files you mean to
commit is the check against that. Keep commits logically separated (the test for a fix can be its own commit or part
of the same one; a docs regeneration that rides along with a code change is fine in the same commit).

## Opening a pull request

- Describe what changed and why, and how you tested it (which command, which test).
- A pull request merges only after its automatic checks pass (pytest, typecheck, the reference-staleness check) and
  it has been reviewed and approved.
- Keep the change scoped to what the title and description say; a drive-by refactor belongs in its own PR.
- By contributing, you agree your contribution is licensed under the Apache License 2.0
  ([LICENSE](LICENSE); section 5 covers contributions). See also [NOTICE](NOTICE).

## Reporting bugs and proposing features

Use the issue templates under `.github/ISSUE_TEMPLATE/`. For a security issue, see
[SECURITY.md](SECURITY.md) instead of filing a public issue.
