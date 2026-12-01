# Getting started

*Part of the [Chat LMP documentation](../index.md).*

This page takes you from a fresh checkout to a first solve in the UI and the same solve from the CLI, in about
ten minutes. Everything runs on 127.0.0.1.

## Install

You need two tools on the machine:
- **[uv](https://docs.astral.sh/uv/)**, which installs Python 3.13 or later and the Python components' dependencies;
- **Node.js** with npm, for the UI (developed on Node 22).

`scripts/dev` does the rest on its first run, and only what is missing:
1. `uv sync` when `.venv/` does not exist: the Python components (solver, agent layer, server), editable
   ([architecture.md](../architecture.md#components));
2. `npm install` in `frontend/` when `frontend/node_modules/` does not exist;
3. `scripts/fetch_cases.py` when Texas2k is missing: it downloads the public Texas2k, IEEE 118 and IEEE 300 cases
   (the only step that needs the internet);
4. a note if there is no basemap archive. The map then draws without a basemap; `scripts/extract_basemap.sh`
   builds one ([data.md](../data.md)).

**Data never goes into git.** Cases, caches, runs and the basemap live in `$CHATLMP_DATA`
(default the platform's user data directory: `~/Library/Application Support/chatlmp` on macOS, `~/.local/share/chatlmp` on Linux; `uv run chatlmp doctor` prints it). Point the variable elsewhere to keep a separate data
directory, in the environment or once in the settings file:

```
CHATLMP_DATA=/path/to/data          # one line in settings.env, beside the default data directory
```

The settings file is `settings.env` in the platform's user config directory (on macOS the same folder as the
default data, on Linux `~/.config/chatlmp/`); `$CHATLMP_SETTINGS` names another file. Every entry point
reads it: the CLI, the MCP server, the API and `scripts/dev`. A variable set in the environment wins.

## Start it

```
scripts/dev                 # API on 127.0.0.1:8770, UI on 127.0.0.1:5180
open http://127.0.0.1:5180
```

Ctrl-C stops both servers. `scripts/dev --api` and `scripts/dev --ui` start one of them. To run a second copy (a
parallel worktree, say), move both ports. This is a first run in a fresh worktree, so npm installs first:

```
CHATLMP_API_PORT=8790 CHATLMP_UI_PORT=5190 scripts/dev
added 53 packages, and audited 54 packages in 862ms
…
Chat LMP → http://127.0.0.1:5190  (API http://127.0.0.1:8790/openapi.json)
  VITE v8.3.4  ready in 856 ms
  ➜  Local:   http://127.0.0.1:5190/
INFO:     Uvicorn running on http://127.0.0.1:8790 (Press CTRL+C to quit)
```

The API answers at `/api/health`:

```
curl -s http://127.0.0.1:8790/api/health
{"ok":true,"basemap":true}
```

`/api/cases` lists every case with `available` and, when it is not available, the `reason`; `default` marks a case
the studio opens on its own. The sample cases are never marked, so nothing opens until you pick a case.

## A first solve in the UI

A first visit opens the **welcome view**: what Chat LMP is, quick actions under **Start here** (Texas2k, IEEE 118,
**Open case…** for your own model, Runs, Agents and the keyboard shortcuts) and every case. A case that is not
available shows the reason instead of its description. This page uses **Texas2k**, a small synthetic sample that
`scripts/dev` fetched on its first run.

![The welcome view: quick actions (Texas2k, IEEE 118, Open case…, Runs, Agents, Keyboard shortcuts) above the list of cases](../screenshots/thermal-dark-welcome.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

1. **Open Texas2k.** Click **Texas2k · ACTIVSg2000** under **Start here** (or the case in the list). It opens
   AC-solved.
2. **Solve.** Press `S` for the Solve tool, then `D` for a DC solve or `A` for AC Newton-Raphson. `Enter` re-solves
   in the current mode.
3. **Read the result.** The top bar gives load 49,776 MW, generation 50,820 MW, losses 1,044.1 MW, max loading
   83.2% and 0 violations, with `AC · 8 IT` and the solve time. The Solve panel shows convergence (8 iterations), the
   mismatch per iteration, Q-limited units (65), islands and dead buses. Lines are coloured by loading (% of rate
   A); `V` cycles the contour (voltage, angle, LMP) and `K` the line colouring.
4. **Open a line.** Press `/`, type `Raymondville` and pick the branch **Raymondville 345 – San Juan 345**; the map
   flies to it and the inspector opens. Click **Open branch** in the inspector, or press `O` (Outage) and click the
   line on the map. The network re-solves and the flows animate to the new state. In AC this is the solve the CLI
   section below runs: Lyford 115 – San Juan 115 loads to 241% of its rating, one overload. **Δ since last edit**
   in the Outage panel shows where the flow went.
5. **Undo.** `⌘Z` restores the exact previous state (`⇧⌘Z` redoes). The Outage panel's **Restore all** closes every
   open branch.

![Texas2k AC-solved with the voltage contour: the Solve panel reports convergence in 8 iterations, 1,044.1 MW of losses and 65 Q-limited units](../screenshots/thermal-dark-solve.webp)<br><sub>[© OpenStreetMap contributors, ODbL](https://www.openstreetmap.org/copyright)</sub>

Press `?` for every keyboard shortcut. The tools are described one by one in [tools/](tools/index.md).

## The same solve from the CLI

Every UI action is a `chatlmp` command with JSON out ([reference](../reference/cli.md)). Run them from the repo
root; `uv run` needs no prior install.

```
uv run chatlmp cases list
{"command": "cases.list", "schema_version": 2, "cases": [{"id": "texas2k", "title": "Texas2k · ACTIVSg2000",
 "available": true, "reason": null, "uploaded": false, …, "plugin": "core"}, {"id": "ieee118", …},
 {"id": "ieee300", …}], "next": ["chatlmp cases show <id>"]}
```

Each case names the `plugin` that registered it (`core` for the three samples); a model you open joins the list as
`upload-<id>`.

```
uv run chatlmp dc --case texas2k
{"command": "dc", "schema_version": 2, "mode": "dc", "converged": true, "summary": {"load_mw": 49775.5,
 "gen_mw": 49775.5, "losses_mw": 0.0, "max_loading": 81.2, "max_loading_branch": 2631, "max_loading_key":
 "1688-1799-1", "violations": {"overloads": 0, "voltage": 0, "rated": 3043}, "solve_ms": 4.25, …}, "top_loaded":
 [{"branch": 2631, "key": "1688-1799-1", …, "loading": 81.2, "label": "Fort Worth 16 G0 – Fort Worth 16 345 #1"},
 …], "provenance": {…, "run": "0e0e02505dc4bc84", "cached": false, …}}
```

Open the same line with an **edit**. A branch is its 0-based row (`2839`) or `from-to-ckt` in bus numbers; find it
with `uv run chatlmp cases show texas2k --elements branch --query "San Juan"` (it lists six, 2839 among them).
`--format table` is for people:

```
uv run chatlmp ac --case texas2k --edit "branch_status branch=2839 on=false" --limit 3 --format table
summary.losses_mw             1,069
summary.max_loading           241.3
summary.max_loading_branch    1929
summary.violations.overloads  1
summary.iterations            9
…
top_loaded
branch  key          from  to    ckt  kv   p       loading  rating  label
------  -----------  ----  ----  ---  ---  ------  -------  ------  -------------------------------
  1929  1099-1116-1  1099  1116    1  115  -341.7    241.3   149.4  Lyford 115 – San Juan 115 #1
   891  1700-495-1   1700   495    1  115     9.3     83.2   12.84  Troy 2 G0 – Troy 2 115 #1
  2616  1672-1786-1  1672  1786    1  345     3.7     82.6    5.18  Dallas 10 G0 – Dallas 10 345 #1
…
diagnostics.q_limited         66
diagnostics.message           converged
```

Asking again returns the cached result (`"cached": true` in `provenance`); `--no-cache` forces a solve. Errors are
JSON with a `fix` line and an exit code: see [troubleshooting.md](troubleshooting.md).

## Your own model, and plug-ins

**Open case…** in the welcome view (or `chatlmp cases import`) opens your own model: PSS/E RAW, CIM/CGMES,
MATPOWER, PowerWorld AUX or a PyPSA network. It stays on this machine ([Open case…](tools/open-case.md),
[import.md](../import.md)).

A plug-in package can add more: a market's cases, commands, views and tools, and the data they read. `uv run chatlmp
doctor` lists the plug-ins loaded, gives every case and input its owner, and names each missing input with the guide
that says how to get it ([extending.md, "Plug-ins"](../extending.md#plug-ins)). With none installed, it lists the
three sample cases (and your uploads) and one optional input, the basemap.

## Next steps

- [Ten minutes on Texas2k](texas2k-tutorial.md): an outage, then an edit that removes one line and adds another, from
  the UI, the CLI and MCP.
- [Concepts](concepts/index.md): cases, edits and snapshots, power flow, contingencies, OPF and SCOPF.
- [Tools](tools/index.md): one page per tool and view, with the CLI command that does the same.
- [Reference](../reference/index.md): every CLI command, MCP tool and HTTP endpoint.
- [Agents](../agents.md): driving it from the CLI or MCP, sweeps and tuning.

## See also

- [Troubleshooting](troubleshooting.md)
- [FAQ](faq.md)
- [Glossary](glossary.md)
- [Data, sources and terms](../data.md)
- the README's "Speed" and "How accurate is it?" sections, at the repository root
