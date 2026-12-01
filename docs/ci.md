# Continuous integration

*Part of the [Chat LMP documentation](index.md).*

Every pull request and every push to `main` runs `.github/workflows/ci.yml`, at the repository root. With
branch protection on `main` requiring its checks (a repository setting, not part of the workflow), a change merges
only when all of them pass. The browser smoke test runs nightly, and on demand, from
`.github/workflows/e2e.yml`, alongside it. Neither workflow needs a secret, both run with read-only
repository permissions, and every action in them is pinned to a release's commit, with its version beside it.

A third workflow, `.github/workflows/pages.yml`, deploys the docs site on every push to `main`. Its actions are
pinned the same way, and it deploys only once the repository's Pages source is set to GitHub Actions
([docs-site.md](docs-site.md), "GitHub Pages").

## What runs

Every job runs the Python that `.python-version` names (3.13), the lowest version the packages declare
(`requires-python = ">=3.13"`).

| Workflow | Check | Runner | What it does |
|---|---|---|---|
| CI | `pytest (ubuntu-latest)`, `pytest (macos-latest)` | Linux, macOS | `uv sync --locked`, the public test cases (below), then `uv run pytest -m "not e2e and not hardening" --ignore=tests/test_docs_reference.py`: the unit, reference, API and agent tests ([testing.md](testing.md)), all but the next two rows' |
| CI | `agent hardening (ubuntu-latest)`, `agent hardening (macos-latest)` | Linux, macOS | the same install and test cases, then `uv run pytest -m hardening`: the agent pipeline's stress, crash, identity, MCP-load and CLI-fuzz suites ([testing.md](testing.md), "The agent hardening suites"), real CLI and MCP processes on IEEE 118, in a step limited to 8 minutes (about 2 minutes on an idle development machine; roughly 3 to 4 expected on a runner) |
| CI | `docs reference is current` | Linux | `tests/test_docs_reference.py`: `docs/reference/` matches the code it is generated from |
| CI | `components install on their own` | Linux | no data: `uv build --package` for `chatlmp-solver`, `chatlmp-agent`, `chatlmp-server` and `chatlmp` (each sdist, then its wheel from the sdist), then, in fresh environments outside the checkout, `uv pip install --no-sources` of those wheels alone: the solver's by itself must import `chatlmp.engine` and `chatlmp.session` with `chatlmp.agent`, `chatlmp.api` and FastAPI absent, and all four together must answer `chatlmp version` and `python -m chatlmp.agent version` in JSON ([architecture.md](architecture.md), "Components"). The UI's wheel needs a built bundle and is left out |
| CI | `frontend typecheck` | Linux | `npm ci`, then in `frontend/`: `npm run typecheck` (alone and with the two test extensions in `frontend/test-ext/`), `npm run test:ext`, `npm run test:unit` ([testing.md](testing.md)), and a production build with the core alone, which must carry no local path and no development server's address |
| e2e | `smoke` | Linux | the dev servers (`scripts/dev`), Playwright's Chromium, then `tests/e2e/smoke.py --runs` and `--imports`; keeps the screenshots it drew, each mode's `smoke.json` and the server log as an artifact for 14 days |

The e2e workflow runs every night at 07:17 UTC. Start it by hand from the Actions tab ("e2e", "Run workflow") and
name the `smoke.py` modes to run (`--runs --imports` by default). Each mode runs in its own process against the same
servers. In a public repository GitHub turns a scheduled workflow off after 60 days without activity in the
repository; "Enable workflow" on the Actions tab turns it back on.

## Data

A runner starts with an empty data directory (`CHATLMP_DATA` in the runner's temp directory) and fills it with
the public test cases only, using the repository's own fetch scripts:

- `scripts/fetch_cases.py`: Texas2k (Texas A&M's ACTIVSg2000, June 2016), IEEE 118 and IEEE 300 (MATPOWER);
- `scripts/fetch_test_models.py psse pypsa`: the PSS/E RAW test files and PyPSA's scigrid-de example.

Both scripts verify every file's checksum. The cases are cached per operating system, under a key that hashes the two
scripts, so a new case or version fetches again and an unchanged one does not (unless GitHub evicted the cache after
7 days unused; the nightly e2e shares the Linux key and keeps it warm). The cache is saved straight after a fetch, not
when the job ends, so a run whose tests fail still keeps what it downloaded. Texas2k comes from a Google Drive
link, which can throttle, so the fetch is retried twice, a minute apart. The CGMES conformity models are left out
(about 400 MB with ENTSO-E's two official packages, as `scripts/fetch_test_models.py` says; licensed non-commercial
share-alike), and so are their tests.

**CI never downloads market data.** A market operator's terms may cap how often a report can be downloaded: for
ERCOT's Data Access Portal, a note made when the ERCOT package was written says at most three downloads of a report in
12 months, which was not checked against ercot.com (`chatlmp_market_ercot.reports.TERMS_NOTE` says the same). So
nothing in CI may spend them: every job that installs the app (pytest, docs reference, components, smoke) points
ERCOT's hostnames at `0.0.0.0` in `/etc/hosts` right after checkout, before installing anything, so an accidental
request fails instead of downloading. The frontend job installs only npm packages.

Without the data a test needs, it skips with the reason, and the run passes. That covers the CGMES models, any case
a plug-in provides (none is installed here) and the basemap (without one, the map draws on a plain ground and
requests no tiles). A new test that reads data beyond the public test cases skips the same way: ask the case
(`chatlmp.testing.cases.available(id)`, or the `cases` marker, as the `texas`/`ieee118` fixtures do: a case whose
plug-in is not loaded is unavailable too), or the module's own `available()`, and call `pytest.skip` with the reason.

The e2e workflow runs only the parts of the smoke test that need nothing beyond the test cases: the shell, the Runs
page and the interface checks (`--runs`), and "Open case…" on Texas2k's PowerWorld files (`--imports`). Their top-bar
check visits each case and page whose data is there, as reported by `/api/cases`, and leaves the others out. The full
run (`uv run pytest -m e2e`) also checks the time series and every tool, and the steps of any smoke extension
(`CHATLMP_E2E_EXT`, [testing.md](testing.md), "Smoke segments").

## Reproduce it locally

The same commands, in an empty data directory inside the checkout (`.test-sandbox/` is git-ignored; a temp directory
would do on Linux, but macOS deletes old-dated files there overnight):

```
export CHATLMP_DATA=$PWD/.test-sandbox/ci/data
mkdir -p "$CHATLMP_DATA"
uv sync --locked
uv run python scripts/fetch_cases.py
uv run python scripts/fetch_test_models.py psse pypsa
uv run pytest -rfEs                     # the pytest checks, docs reference included; -rs lists each skip's reason
npm --prefix frontend ci && npm --prefix frontend run typecheck && npm --prefix frontend run test:unit
```

Run it in an environment with no plug-in installed, as a runner's is. The suite's own sandbox
([testing.md](testing.md)) still overlays the data directory, so the run writes nothing into it. A machine with more
data than a runner (the CGMES models, a plug-in's inputs) runs those tests instead of skipping them; an Ubuntu
container with only the checkout and the fetched cases reproduces a runner exactly.

For the browser smoke test, start `scripts/dev` with the same `CHATLMP_DATA`, run `uv run playwright install
chromium` once, then `uv run python tests/e2e/smoke.py --runs` and `uv run python tests/e2e/smoke.py --imports` with
`CHATLMP_E2E_SANDBOX` set to that directory too: the smoke drives only servers on a sandbox, and this directory is
one ([testing.md](testing.md), "The e2e sandbox"). The workflow sets it the same way.

To lint the workflows, run [actionlint](https://github.com/rhysd/actionlint) (it runs shellcheck on every `run:`
step too); its container image needs nothing installed:

```
docker run --rm -v "$PWD/.github:/repo/.github:ro" -w /repo rhysd/actionlint:1.7.12 .github/workflows/ci.yml .github/workflows/e2e.yml .github/workflows/pages.yml
```

## When a check fails

- **`docs reference is current`**: run `uv run python scripts/gen_reference.py` and commit what it writes.
- **`frontend typecheck`**: `npm --prefix frontend run typecheck` shows the same errors, and `npm --prefix frontend
  run test:unit` the same failing unit test (one JSON line per test).
- **`components install on their own`**: run the job's `run:` steps, with the wheels' environments in a directory
  outside the checkout, as the job does, so the checkout's uv settings and files play no part. A component that
  imports one above it, or a package it does not declare, usually also fails `tests/test_suite_hygiene.py`
  ([architecture.md](architecture.md), "Components").
- **`pytest`** and **`agent hardening`**: the job's log lists every failure, error and skip reason, and a failed job
  keeps its JUnit report as an artifact. A test that passes on a machine with more data and fails on a runner reads
  data a runner does not have: make it skip when that data is missing, as above, then re-run the empty-data commands
  to confirm.
