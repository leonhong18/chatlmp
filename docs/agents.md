# Chat LMP for agents: the CLI, the MCP server, sweeps and tuning

Chat LMP is built to be driven by an agent as well as by a person. Everything the UI can do is a command
of the `chatlmp` CLI and a tool of the `chatlmp` MCP server. All three sit on one engine and one session
model, so an agent's run opens in the UI and a UI session can be handed to an agent.

A design rule holds here too: **the network never learns.** Every evaluation of a network command, whether
one command, a sweep scenario or an optimiser step, is a real solve of the loaded network (a plug-in's own
commands can be other models, such as estimates or forecasts; `chatlmp guide` lists each plug-in). Tuning changes
*inputs* (ratings, impedances, loads, offers); shift factors are always solved from the resulting network.

The name is a placeholder. The command, the MCP server name and the display name live in
`packages/solver/src/chatlmp/brand.py`; the console script is declared in the root `pyproject.toml`, and
`tests/test_agent_packaging.py` holds its name equal to `brand.py`'s, so a rename is that line and the script's name.

## What the agent interface offers

| | Chat LMP |
|---|---|
| Interface | CLI and MCP on macOS and Linux (not Windows: the run store's file locks are POSIX); JSON in and out |
| Schemas | `chatlmp schema <command>`: JSON Schema for every input and output |
| Errors | typed codes, a `fix` line, meaningful exit codes |
| Reproducibility | runs addressed by the hash of case, edits and inputs; cached; seeds explicit; provenance on every result |
| Scale | the local worker pool (CPUs − 2, at most 10, by default; `CHATLMP_WORKERS`); jobs with ids, progress, cancel and resume |
| Designs | grids, random, Latin hypercube and Monte Carlo built in |
| Calibration | `tune`: SciPy optimisers over solver inputs, every evaluation a solve |
| Agent protocol | MCP (stdio), with a start / poll / results pattern for long jobs |

## Quick start

Shell only, no MCP: from a checkout, without reading it first (there is no published package to fetch yet):

```
uv tool install --from /path/to/your/checkout chatlmp   # once; puts `chatlmp` on PATH
# or, without installing anything:
uvx --from /path/to/your/checkout chatlmp commands

chatlmp doctor                                 # data dir, cases, workers, versions; `fix` if something's missing
chatlmp guide                                  # the model, eight commands with an example each, the job pattern
chatlmp commands                                # every command, one line each (JSON)
chatlmp dc --case texas2k                       # DC power flow: summary and the most loaded branches
chatlmp ac --case texas2k --edit "branch_status branch=1834 on=false"
chatlmp opf --case texas2k --format table
chatlmp schema opf                              # input and output JSON Schemas
chatlmp sweep run examples/sweeps/corridor.yaml --detach
```

Working from a checkout instead: `uv sync` installs the `chatlmp` console script into `.venv/bin/`, and
`uv run chatlmp …` works even without that. Where only the agent layer and the solver are installed (no `chatlmp`
distribution, so no console script), `python -m chatlmp.agent …` is the same CLI
([architecture.md](architecture.md#components)). Either way `chatlmp doctor` is the first command to run: it
names `$CHATLMP_DATA`, which cases are available there and why not otherwise, the worker count, and the
tool, engine and schema versions, with a `fix` line (and exit 4) when no case can load. The cases come from
`uv run python scripts/fetch_cases.py`, run once in the checkout ([data.md](data.md)). The installed tool is the
core alone; plug-in packages (a market's cases and commands, say) add their own commands when installed beside it,
and `doctor` and `guide` name the loaded ones ([extending.md](extending.md#plug-ins)). For MCP instead of a
shell, or to drop in a ready skill or prompt, see [Connect your agent](#connect-your-agent) next.

## Connect your agent

The shell path above needs no server. For a client that speaks MCP, point it at `chatlmp mcp` (stdio); see
[The MCP server](#the-mcp-server) below for the protocol. Replace `/path/to/your/checkout` with your checkout's path
(or drop `--directory …` and use the installed `chatlmp` command from the quick start above). Each snippet
follows its client's documented config layout as of when this page was written; clients change these formats, so
check yours against its own docs if one is refused. The opencode snippet in particular was not re-checked against
opencode's docs for this release. `tests/test_agent_packaging.py` parses every one here (as JSON, or as TOML for
Codex's native format) and checks the key each puts the server under; it cannot check the clients' docs.

The server reads its cases from `$CHATLMP_DATA`, like the CLI (unset: the settings file's data directory, else the
platform default; [data.md](data.md)), so fetch the cases there first (`uv run python scripts/fetch_cases.py` in the
checkout) and run `chatlmp doctor` to see which are available. A client starts the server with its own environment,
not your shell's: if you set `CHATLMP_DATA`, pass it in the config, with `-e CHATLMP_DATA=/path/to/data` on
`claude mcp add`, `--env CHATLMP_DATA=/path/to/data` on `codex mcp add`, or an `env` object beside `command` in a
JSON config (opencode's is `environment`; an `env` table in Codex's TOML). `chatlmp guide` prints the launch command
for your checkout.

**Claude Code** (`.mcp.json`, project scope, or `claude mcp add --scope user` for every project):

```json
{
  "mcpServers": {
    "chatlmp": {
      "type": "stdio",
      "command": "uv",
      "args": ["run", "--directory", "/path/to/your/checkout", "chatlmp", "mcp"]
    }
  }
}
```

or the one-liner: `claude mcp add chatlmp -- uv run --directory /path/to/your/checkout chatlmp mcp`.

**Codex CLI** (`~/.codex/config.toml` or `.codex/config.toml`, a TOML table, not JSON):

```toml
[mcp_servers.chatlmp]
command = "uv"
args = ["run", "--directory", "/path/to/your/checkout", "chatlmp", "mcp"]
```

or `codex mcp add chatlmp -- uv run --directory /path/to/your/checkout chatlmp mcp`, which writes exactly
the TOML above.

**Gemini CLI** (`~/.gemini/settings.json`):

```json
{
  "mcpServers": {
    "chatlmp": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/your/checkout", "chatlmp", "mcp"]
    }
  }
}
```

**Cursor** (`.cursor/mcp.json`, project, or `~/.cursor/mcp.json` for every project):

```json
{
  "mcpServers": {
    "chatlmp": {
      "type": "stdio",
      "command": "uv",
      "args": ["run", "--directory", "/path/to/your/checkout", "chatlmp", "mcp"]
    }
  }
}
```

**opencode** (`opencode.jsonc`; `opencode mcp add` walks you through adding a server interactively instead):

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "chatlmp": {
      "type": "local",
      "command": ["uv", "run", "--directory", "/path/to/your/checkout", "chatlmp", "mcp"]
    }
  }
}
```

**pi** ≥ 0.99 has a built-in MCP client: `pi mcp add chatlmp -- uv run --directory /path/to/your/checkout
chatlmp mcp`, which writes `~/.pi/agent/mcp.json` (or `.pi/mcp.json` for the project). Older pi has none;
install the community `pi-mcp-adapter` extension instead (`pi install npm:pi-mcp-adapter`, which turns off
pi's own MCP client where present), then add the same server by hand to the same file:

```json
{
  "mcpServers": {
    "chatlmp": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/your/checkout", "chatlmp", "mcp"]
    }
  }
}
```

**A skill instead of a config line.** `skills/chatlmp/SKILL.md` is a portable skill (when to use it, the
guide, a few recipes) that drops into any agent's skills directory without touching MCP config at all; it tells
the agent to reach for the shell commands above. `examples/agent-prompts/` has three copy-paste prompts to try
once you are connected, one way or the other.

## The model: targets, edits and snapshots

Every network command acts on a **target**: a case, optionally a snapshot, and an ordered list of edits.

```
--case texas2k                 a case id (`chatlmp cases list`): every network command names one, or a snapshot
--snapshot 7c1e9a2f04b1        a saved case + edits (replaces --case)
--edit "<op> key=value …"      an edit, applied in order after the snapshot's own (repeatable)
--edit '{"op": "load_scale", "area": 7, "factor": 1.1}'   the same, as JSON
--edits-file patch.json        edits from a file, after the --edit ones: a JSON list, or a patch (compare.md)
```

The edit vocabulary is the UI's, extended for agents (`chatlmp edits` lists it with schemas, an example and the
PyPSA call of each op). The network ops add, remove and set elements of the case's `pypsa.Network`
([flexibility.md](flexibility.md)); the others change the operating point:

```
--edit "add_bus name='Pecos West 345' number=90001 kv=345 lon=-103.5 lat=31.4"
--edit "add_branch name=pecos-tie from=90001 to=1858 x=0.0083 r=0.0009 b=0.12 rate=1200"
--edit "add_gen name=my-ccgt bus=90001 pmax=500 pmin=150 fuel=gas cost=24.5"
--edit "add_load name=dc-1 bus=1857 pd=120 qd=30"
--edit "remove gen=my-ccgt"      --edit "remove branch=1855-1858-1"      --edit "remove bus=90001"
--edit "set gen=12 pmax=400 cost=22"   --edit "set branch=1834 x=0.012 rate=700"   --edit "set load=L1857 pd=140"
```

| op | fields | what it does |
|---|---|---|
| `add_bus` | `name`, `number`, `kv`, and `lon`+`lat` or `sub=<bus>` (co-located); `area`, `zone`, `vmin`, `vmax` | a new bus |
| `add_branch` | `name`, `from`, `to`, `x` (pu); `r`, `b`, `rate`, `rate_b`, `rate_c`, `tap`, `shift`, `kind` (`line`/`transformer`), `ckt`, `on` | a new line or transformer |
| `add_gen` | `name`, `bus`, `pmax`; `pmin`, `p`, `v`, `qmax`, `qmin`, `fuel`, `cost`, `c2`, `c0`, `storage`, `on` | a new unit (storage: `pmin = -pmax`, no state of charge) |
| `add_load` | `name`, `bus`, `pd`; `qd` | a new load |
| `remove` | one of `bus`, `branch`, `gen`, `load` | removes it (a bus with everything connected to it) |
| `set` | one of `bus`, `branch`, `gen`, `load`, and attributes (`pmax` or PyPSA's `p_nom`, `rate` or `s_nom`, `cost` or `marginal_cost`, `on` or `active`, `x` pu or `x_ohm`, …) | sets them (`chatlmp edits` lists every attribute) |
| `branch_status` | `branch`, `on` (omit to toggle) | open or close a branch |
| `branch_rating` | `branch`, `mva`, `which` (`a`, `b`, `c`; default `a`) | set a rating; `a` is the limit every tool enforces |
| `branch_impedance` | `branch`, `r`, `x`, `b`, or `x_scale` | set or scale impedance (a new factorization) |
| `constraint_limit` | `interface` (name) or `branch`, `mw` | the limit of an imported monitored interface, or a branch's rating |
| `load_scale` | one of `area`, `zone`, `bus`; `factor` | scale P and Q load; the change is redispatched over online units by headroom |
| `transfer` | `source`, `sink` (`{kind, id}` as for `ptdf`), `mw` | inject `mw` at the source group and withdraw it at the sink group (no unit limits, as in a transfer study) |
| `gen_p` / `gen_v` / `gen_status` | `gen`, `mw` / `pu` / `on` (omit to toggle) | one unit's dispatch (clipped to its limits), voltage setpoint (clipped to 0.85–1.15 pu) or status |
| `renewables` | `fraction` (0–1) | wind and solar availability as a share of nameplate |
| `cost_model` | `model`, `costs`, `file` | one of the case's cost models: `studio` (fuel-based, the default) or `case` on Texas2k; `default`, `case` or `uploaded` on an upload. Or a table of your own: `costs` maps unit names (the network payload's `gens` key) to MATPOWER gencost rows (`[2, 0, 0, 3, c2, c1, c0]`), and a unit it leaves out keeps the network's own costs; on the command line `file=costs.json` reads that table from a JSON file, e.g. `--edit "cost_model model=mine file=costs.json"`, and the run records the table, not the path. The studio's **Load costs…** records its table this way, so a snapshot or Copy as CLI of such a session replays it (Copy as CLI writes the table to a file it names). An upload also keeps its loaded costs with its files ([import.md](import.md#costs)) |
| `restore_branches` | | every branch back to its status in the network |
| `reset` | | back to the case |

Every number must be finite: `NaN`, `Infinity` and a number too large for a float (`1e999`) are refused in any edit or
input (`invalid_input`, exit 2), as are unknown fields, and an impedance or `x_scale` is at most 1e6 pu in magnitude;
open a branch with `branch_status` instead. A network that still cannot be factored is `solve_failed` ("singular
network"), not a bug. The API applies the same validation to the UI's edits.

**Element references.** A branch is its row in the case (`1834`), its name, or `from-to[-ckt]` in external bus
numbers (`5001-5002-1`); a bus is its external number or name; a generator is its row in the case or its name
(`5001-1`); a load is its name (`L5001`) or its bus's number. Case rows never move under an edit; an element an edit
added is reached by the name its `add_*` op gave it ([flexibility.md](flexibility.md), "Identity"). Results use the
same identity: a row's `branch` or `gen` is the case row and its `key` the name, so a ranked row fed back into an edit
reaches the element it describes, after any add or remove.
`chatlmp cases show <id> --elements branch --query "<text>"` finds them.

**Snapshots.** `chatlmp snapshot create --case texas2k --edit … --label "west +10%"` stores case + edits and
prints the snapshot id: the first 12 hex digits of the SHA-256 of the canonical JSON of the case fingerprint and
the edit list. The same case and edits always give the same id. Snapshots open in the UI
(`chatlmp ui <snapshot>` prints the link, `http://127.0.0.1:5180/?snapshot=<id>`), and the UI's
command palette has **Hand this session to an agent**, which saves the live session as a snapshot and copies a
ready-to-run command. `chatlmp snapshot pull` does the same from the CLI (it reads the running API on
127.0.0.1). The case fingerprint is the case's pypsa Network's since the PyPSA rebuild ([pypsa.md](pypsa.md)), so a
snapshot stored before it no longer opens ("the fingerprint scheme changed in this release"): `snapshot show`
still has its edits, and `snapshot create` with them makes the current one.

## Command map

| Group | Command | What it returns |
|---|---|---|
| Discovery | `guide` · `doctor` · `commands` · `schema <command>` · `edits` · `version` | the one-page guide (plain text); the setup check (data directory, cases and why one is not available, workers, versions; exit 4 when no case is); the command list; JSON Schemas; the edit vocabulary; tool and engine versions |
| Cases | `cases list` · `cases show <id>` · `cases import <files…>` · `cases export <target> --to raw\|m\|pypsa` | providers and availability; size, areas, zones, elements; an import report; a written file |
| Snapshots | `snapshot create` · `snapshot show <id>` · `snapshot list` · `snapshot pull` · `ui <id>` | case + edits by hash; the UI link |
| Compare | `compare --base <snapshot\|run\|case> --other <…> [--command dc\|ac\|opf\|scopf] [--patch-out <file>]` | two states of one case under one solve: summary deltas, the top movers per table (branch flow, loading and μ, bus LMP and voltage, unit output, scopf pairs), switched elements, and the patch that turns base into other, re-applied with `--edits-file` ([compare.md](compare.md)) |
| Model | `edit add\|remove\|set\|list\|check` | `add`, `remove`, `set`: a validated op, appended to `--edits-file`; `list`: a file's ops; `check`: the edits applied without solving, with what each added, removed and islanded, dead load and the snapshot id ([flexibility.md](flexibility.md)); MCP tool `edit` |
| Solves | `dc` · `ac` · `opf` | summary, the most loaded branches (and binding constraints and λ for `opf`); `--full` adds every bus, branch and unit; `--engine kernel\|pypsa` picks who solves (the kernel by default, shown by `doctor`; PyPSA for comparison: [pypsa.md](pypsa.md) "The end state"). `ac` on a case with voltage controls adds `controls` (tap steps, shunt switchings, statuses; the `ltc` and `shunt` tables with `--full`), and `--no-controls` holds them at the file's positions ([voltage-controls.md](voltage-controls.md)) |
| | `pypsa check` | both engines on one target (`--command dc\|ac\|opf`): `agree`, the largest difference per metric with its tolerance and where, the switched, binding and violated sets, and each engine's times ([pypsa.md](pypsa.md#chatlmp-pypsa-check)) |
| | `scopf [--engine pypsa\|kernel]` | security-constrained DC-OPF with reserves ([scopf.md](scopf.md)), a job: λ and LMP components, binding (element, contingency) pairs, MCPCs; tables `bus`, `branch`, `gen` (with AS awards) and `pair` (with `outaged` and `tripped`, the component names a contingency takes out). `--engine pypsa` grows PyPSA's own LOPF by constraint generation, `kernel` the kernel's LP (the same certified optimum; the kernel by default, PyPSA opt-in; named in `provenance.engine`) |
| | `timeseries` | a SCOPF for every hour of `--start` (and `--days`), each on that hour's topology, from an inputs file's load, wind and solar (`--inputs examples/timeseries/texas2k-day.csv`, a synthetic day) or a plug-in's inputs provider ([timeseries.md](timeseries.md)), a job: per hour λ, zone prices and binding pairs (tables `hour`, `pair`, `zone`), the pairs that bind most, and Parquet per hour in the run directory. No coupling between hours. |
| Contingency | `n1` | full AC N-1 by default (`--ac-top-k` for the labelled fast screen); a job |
| | `n11` | N-1-1: every second outage after the worst `--k` first outages of the DC N-1 screen (exact rank-2 updates), pairs ranked by the overload the second outage adds, the top `--ac-top` re-solved in AC; tables `pair` and `outage` ([n11.md](n11.md)); a job, id prefix `n11-` |
| Transfer | `atc` | transfer capability with contingencies (FCITC) from a source to a sink (bus/POI, bus set, area, zone, `system:0`), one or several directions (`--directions 'area:5>area:7'`, `--reverse`): the limiter table and AC confirmation ([hosting.md](hosting.md)); a job |
| | `hosting` | injection capability and load hosting at every candidate bus (kV ≥ 138 by default) before any N-1 violation, with each site's binding limiter; DC screen on the worker pool, AC check of the best sites; tables `bus` (`gen_mw`, `load_mw`, limiters); a job |
| Sensitivities | `ptdf` (alias `transfer`) · `lodf` · `otdf` | analytic factors from the solved network's LU; top elements, first-limit transfer. `lodf` and `otdf` take one outaged branch or several (`--outage` repeated: a multi-element outage by the Woodbury identity, exact to re-solving); an outage that islands buses (`radial: true`) has no LODF, so its factors are null and its rows are ranked by how much the re-solved flow moves |
| | `sens dlmp` | analytic, from the OPF duals: the marginal cost of load at a bus, area or zone, its energy and congestion terms, and the marginal units |
| | `sens fd` | any metric with respect to any edit field by finite differences: central differences at h and h/2, Richardson extrapolation, an error estimate, step control and a kink detector |
| Scale | `sweep run\|status\|cancel\|results\|summarize\|list` | designs on the worker pool, Parquet results, DuckDB queries |
| | `tune run\|status\|results\|cancel` | an optimiser over input parameters; the best snapshot |
| Jobs | `jobs list\|status\|wait\|cancel\|resume\|results` | every long run (N-1, SCOPF, time series, sweep, tune); `jobs wait` exits 0 when the job is done, 6 at its timeout, 7 when it was cancelled or died, and with the job's own error when it failed |
| Runs | `runs list` · `runs show <id>` · `runs open <id> [--scenario n]` | every job, sweep, tune and snapshot as the UI's Runs page lists them (filters `--kind`, `--state`, `--case`); one run's inputs, the command that runs it again and its results; its network saved as a snapshot with the UI link ([runs.md](runs.md)) |
| Agents | `mcp` | the MCP server (stdio) |

`chatlmp <command> --help` gives every flag with an example and the usual next step. These are the core's
commands; a plug-in package adds its own groups, and `chatlmp commands` lists every command installed, with the
`plugin` that added it.

### Start here: `guide` and `doctor`

`chatlmp guide` is one page of plain text (about 80 lines; the only output besides `--help` that is not JSON;
`--format json` wraps it): what the tool is, the output conventions, targets, edits and snapshots, eight commands with
an example each, the job pattern, the exit codes, how to connect over MCP and where data lives. Over MCP it is the
`guide` tool, and the server's instructions point to it. `chatlmp doctor` checks the setup and says what to do
about anything missing: the data directory and where it was set, each case with whether it is available and why
not, the worker count and whether the pool can run as processes here, versions (tool, engine, schema, Python and the
main libraries), whether the command is on `PATH`, the MCP launch command, and whether the UI and API answer on
127.0.0.1 (`--no-ui` skips that). Its `inputs` list covers everything the installed features read: the core's basemap
and each plug-in's inputs, each with whether it is here, what is missing, which features need it or
run with less without it, the command or download that gets it, the plug-in that added it, and `doc`, the section that
explains it (the core's in data.md, a plug-in's in its own guide). `features` says which features are ready and what
each still lacks. Missing inputs are not problems: Texas2k and the other test cases need none of them. It exits 4
(`unavailable`) when no case is available, with the whole report in the error's `details`.

## Output conventions

- **JSON by default**, one document on stdout; progress and logs go to stderr. `--format table` is for people (a
  table cell is cut at 120 characters, but a notice, a market's statements, a credit and notes print whole below
  their table, and a labelled `status` stands without the bare `solver_status` beside it), `--format parquet --out
  <dir>` writes every element table (`bus.parquet`, `branch.parquet`, …) and prints where.
- **Compact by default.** A solve returns its summary and the top `--limit` elements (default 10), not thousands
  of rows; `--full` returns every array in the API's columnar layout. MCP outputs are capped at 64 KB and say so:
  `truncated` lists the cut `paths` (a table is shortened by rows, every column to the same length; a whole table
  goes only when even that does not fit, listed under `dropped`), the `max_bytes` and a `fix` naming the command
  that gets the rest.
- **Units and precision** are the API's: MW to 0.1, p.u. to 1e-4, $/MWh to 0.001, angles in degrees. NaN and ∞
  are `null` (the CLI and the MCP server both convert at the boundary, so no result can print a bare `NaN`); an
  unrated case's loadings, like IEEE 118's, are `null` too.
- **Every solve and every job result has a `provenance` block** (discovery, case, snapshot and listing commands
  answer without one): the tool name and version, the engine fingerprint (a hash of every `.py` file of the package), the case
  id and fingerprint, the snapshot and edits, the topology hash (in-service branches and units), the data vintages
  the case reports, the run hash, whether it came from the cache, and the seed when there is one. `dc`, `ac`,
  `opf` and `scopf` add `engine` (`{"name": "kernel" | "pypsa", "pypsa": <version>}`): which engine solved, and the PyPSA release
  the case model is ([pypsa.md](pypsa.md)).
- **A case's notice travels with it.** When a case carries a notice (its provider's own plain-text caveat), every
  result of a command run on that case (`--case` or `--snapshot`), cached or from a job, has it as a top-level
  `notice`, as do `cases show`, `cases list` and `doctor` (per case; `null` when the case's provider declares none); a
  result on a case without one has no `notice` field. A command on a stored run or state carries its case's notice
  too: `compare`, `sweep run`, `sweep results` and `summarize`, `tune`, `snapshot create` and `show`, `edit check`,
  `jobs status` and `results`, `runs show`, `cases export`, and the saved `result.json`, `sweep.json`, `tune.json`
  and `scalars.json` (several cases: each notice once, joined by a blank line), and every Parquet file that
  `--format parquet`, a sweep or a tune writes (its key-value metadata, `notice`); the hours a time series writes
  carry it only in its `result.json`, not in their own metadata. `--format table` prints a notice whole, never cut.
  An export keeps it whole in the file (RAW: the second heading line, of which PSS/E itself shows only the first 60
  characters; MATPOWER: `%` comment lines; netCDF: the network's `meta`; the result's `notice_kept` says where), and
  `cases import` of that file carries it again. The listings that span many cases and hold only ids and labels carry
  none: `runs list`, `jobs list`, `sweep list` and `snapshot list` (and the API's `GET /api/runs`); a run read from
  one of them (`runs show <id>`) carries its case's. **Repeat the notice in your answer**, whole, whenever you report
  a result that has one: it says what the numbers are not (an approximate reconstruction, not endorsed by its
  sources) and what licence its data is under.
- **Errors** are a JSON document on stdout, `{"error": {"code", "message", "fix", "details"}}`, with an exit code
  that says what kind. Every error has a `fix` (the command's own help or schema when nothing more specific
  applies). Three non-zero exits still print a result, with the same `error` block beside it: a diverged AC solve
  (5, with its diagnostics), a job handle returned before the job finished (`--wait`: 6), and a foreground job that
  was cancelled (7, with its results so far). `--format parquet` writes the tables of the first and the last and
  exits the same way. So any non-zero exit has `error.code`, `error.message` and `error.fix`.

| Exit | Code | Meaning |
|---|---|---|
| 0 | | success |
| 1 | `internal` | a bug: please report it with the command |
| 2 | `usage`, `invalid_input` | the request is malformed; `fix` says what to change |
| 3 | `not_found` | no such case, snapshot, element, run or date |
| 4 | `unavailable` | the data is not built yet; `fix` names the build command |
| 5 | `solve_failed` | AC diverged or the OPF is infeasible; the result has the diagnostics |
| 6 | `pending` | the job is still running; poll again |
| 7 | `cancelled` | the job was cancelled or its process died (`jobs resume` runs it again: sweeps skip their finished scenarios and tunes replay theirs from the cache; other jobs start over). A job interrupted before it wrote any result (Ctrl-C) has none to fetch: its handle offers only `resume` |
| 8 | `refused` | a boundary: e.g. an uploaded model over MCP without `--allow-uploads` |

Ctrl-C exits 130, the shell's convention, with a `cancelled` error document.

### Conformance

`tests/test_agent_contract.py` checks this contract mechanically, so it holds for any agent, not only the ones that
were tried. Every command that takes a target runs as its own process on Texas2k, IEEE 118 and IEEE 300 (and on
each grid case an installed plug-in adds), the way an agent runs it: one JSON document on stdout that validates
against the command's own output schema (Draft 2020-12), no `NaN` or `Infinity`, a `provenance` block, exit 0 and
an empty stderr. Jobs are started with `--detach` and followed with `jobs status`, then waited for (the result is
checked too) or cancelled; a case with no network model that an installed plug-in adds (a PTDF-form case, say) must be
refused cleanly by each of them. One test per exit code 2-8 runs the exact failing
command, every command's `--help` must have an example and a next step (and every example must parse), `commands`
must list every command, `guide` must stay under 120 lines, and the same command twice must give the same JSON
apart from timings and provenance's `created` and `cached`. Every command that takes a target also runs on IEEE 118
after edits that remove and add branches and units, and every id it reports (rows, fields, lists, `--full` tables)
must name, with the `key` beside it, one element of the edited network ([flexibility.md](flexibility.md),
"Identity"). The processes see a sandboxed data directory (the cases symlinked read-only), so the test writes
nothing to the shared data.

The agent hardening suites ([testing.md](testing.md), "The agent hardening suites") hold the same contract under the
conditions an agent creates: several MCP servers and CLI processes at once on one store, a job runner killed mid-run
and resumed, the same request in fresh processes, every MCP tool's error path in one burst, and a seeded fuzz of every
command's arguments. Under it, `--input` must be a JSON object, and a file the call names that cannot be read (or a
`--out` that cannot be written) is a usage or input error, never exit 1.

## Reproducibility and the cache

A **run hash** is the SHA-256 of the canonical JSON of: the engine fingerprint (a hash of every `.py` file of the
package), the installed versions of the libraries a solve's numbers depend on (NumPy, SciPy, HiGHS, PyPSA, linopy,
pandas: an upgrade can split tied units differently), the session defaults agent solves run with
(`docs/approximations.json`), the case fingerprint (its Network's static frames and metadata: the contingency list,
monitored set, cost models and nameplate count with the tables), the edits, the command and its inputs (presentation
flags such as `--format` and `--limit` excluded) and what else a command says it depends on (a sweep's case
fingerprints, a time series' inputs file content or its provider's data vintages). Results are cached by that hash under
`runs/cache/` of `$CHATLMP_AGENT_DATA` when it is set, else of `$CHATLMP_DATA`, so asking again is free and a
changed engine or rebuilt case misses the cache by
construction. A long-lived process (the MCP server) sees a rebuild too: each command stats the case's files and
reloads a case whose files changed, so nothing needs a restart after a case is rebuilt.
`--no-cache` forces a solve. Random designs and stochastic optimisers need an explicit `seed`.

## Jobs

Long work is a job: `n1`, `n11`, `scopf`, `timeseries`, `atc`, `hosting`, `sweep run` and `tune run` (and a plug-in's
long commands). A job's id is its run hash with a prefix (`n1-`, `n11-`, `sc-`, `ts-`, `atc-`, `ho-`, `sw-`, `tu-`), so
starting the same work twice finds the same job. A job lives in `$CHATLMP_DATA/runs/<id>/`: `job.json` (state, progress, ETA,
pid, error), `result.json`, and the result frame (`frame.npz`; `--format parquet` writes its tables) or, for sweeps,
tunes and time series, their own Parquet files.

- In the CLI a long command runs in the foreground with progress on stderr; `--detach` returns the job handle at
  once and `--wait <s>` waits that long, then returns the job handle if it is still running (exit 6).
- A **job handle** has the envelope (`command`, `schema_version`), the `job` id, its `state`, `progress` (done,
  total, elapsed and ETA), `created`, `updated`, `dir`, the `next` commands, and `provenance` naming the run hash,
  case, snapshot and edits the result will carry. A long command's output schema (`chatlmp schema n1`) is
  therefore "the result or a job handle".
- `jobs status <id>` and `jobs wait <id>` poll; `jobs cancel <id>` stops it (finished scenarios, solved outages and
  solved hours are kept); `jobs resume <id>` restarts a cancelled or lost job, and finished scenarios come back from the cache.
- States: `queued`, `running`, `done`, `failed`, `cancelled`, and `lost` (the process died; resume it). Whoever runs
  a job holds a lock on its `.run.lock` from submission to the end, and the system releases it however the runner
  dies (SIGKILL, the OOM killer, a reboot), so a dead runner's job reads `lost` at once; the `pid` in `job.json` is
  for display only, since another process may have it by now (a job directory from before the lock existed falls
  back to it). These locks, like the store's own, are `flock`: keep the agent store on a local filesystem, or on NFS
  mounted with `local_lock=flock`. A dead runner's pool workers exit too, within about a second: each watches the
  process that owns its pool. `jobs results` and `jobs wait` answer a job that did not finish alike: a lost one is
  `cancelled` (exit 7), a failed one its own error.
- A job's id and provenance name the case as it was when the job was submitted. If the case is rebuilt before the
  runner starts, the job fails (`invalid_input`, "changed since this job was submitted") rather than solve the new
  network under the old id, and `jobs resume` refuses the same way: submit the command again for a new job. A resume
  also refuses once the same inputs make another run id (the engine was edited, or the data a time series reads
  changed), so a run never mixes old and new results under one id. A job whose every request is its own run
  (`per_request`, [below](#adding-a-command)) restarts under its own id instead.
- A run that starts again (`--no-cache`, a resume) first removes the previous run's `result.json` and `frame.npz`:
  if it is interrupted, `jobs results` has only what this run wrote.
- **In an agent's sandbox** (macOS Seatbelt, as Claude Code's and Codex's `workspace-write` use) no process pool can
  start: the sandbox denies the semaphore-limit sysctl that Python's `ProcessPoolExecutor` reads first. The pool's
  work then runs one task at a time in the command's own process (`engine/parallel.py`): the results are exact, only
  slower, stderr carries one note, and `provenance.pool` is `{"mode": "serial", "reason": …}`. `chatlmp doctor`
  reports the mode under `workers`. A solve never loads matplotlib, seaborn or plotly: PyPSA imports its plotting stack, and in a new home
  directory matplotlib would first build its font cache (about 8 s; a sandbox's read-only home would rebuild it on
  every call), so `pypsa_model/deferred.py` loads it only if something plots. A fresh home's first `dc` takes about
  1.3 s. If something does plot and `MPLCONFIGDIR` is unset with matplotlib's default not writable, matplotlib's
  cache goes to the platform's user cache directory, `$CHATLMP_DATA/cache/matplotlib` or a per-user temporary
  directory (this user's own, mode 0700).
- Over MCP, a long tool starts the job and waits up to `wait_s` (default 20 s): the result if it finished,
  otherwise the handle and a `next` hint to call `jobs_status`, then `jobs_results`.

## Sweeps

```yaml
# examples/sweeps/corridor.yaml: re-rate the corridor the base-case OPF binds on, and see where prices move
name: corridor-rating
case: texas2k
command: opf                       # any command: dc | ac | opf | n1 | ptdf | lodf | otdf | timeseries | …
inputs: {}                         # the command's inputs (as in `chatlmp schema opf`)
edits:                             # applied after the base snapshot; $name is a parameter
  - {op: branch_rating, branch: 2947, mva: $rating}     # Houston 2 345 – Houston 12 345 #1
  - {op: load_scale, area: 5, factor: $west}             # area 5 is WEST
parameters:
  rating: {range: [340, 1020], steps: 5}   # an even grid; or values: [...], uniform, normal, lognormal, choice
  west: {range: [0.95, 1.10], steps: 4}
design: grid                       # grid | random | lhs | montecarlo (samples: and seed: for the last three)
metrics:                           # a block list: YAML cannot parse [ inside a flow list such as [a, b[1]]
  - opf.lambda
  - summary.binding
  - branch.loading[2947]
  - bus.lmp[1891]
  - max(bus.lmp)
record: [bus.lmp, branch.loading]  # whole columns per scenario, as long tables
```

- **Commands.** A sweep's or tune's command is a solve: a command that takes a target, runs as a job or is cached,
  and writes nothing but its result. `snapshot create`, `cases import|export`, `edit`, `runs open`, any plug-in
  command that writes (`side_effects`, [below](#adding-a-command)) and the `sweep`, `tune` and `jobs` commands are
  refused (`invalid_input`), since the pool would run them side by side.
- **Designs.** `grid` is the product of every parameter's values; `random` and `montecarlo` draw independently
  (Monte Carlo from each parameter's distribution: `uniform: [lo, hi]`, `normal: [mean, sd]`,
  `lognormal: [mu, sigma]`, `choice: [a, b, …]`); `lhs` is SciPy's Latin hypercube, mapped through the same
  distributions.
- **Checked first.** Selectors naming an element that is not in the network are refused when the sweep is planned;
  a metric or record the command does not give (`bus.lmp` from `dc`, a misspelt `summary.*`) is found on the first
  scenario, which runs alone before the pool starts: the sweep stops there with `invalid_input`.
- **Parallel.** Scenarios run on the worker pool (`CHATLMP_WORKERS`, default 10 here). Inside a scenario
  an N-1 runs serially, since the pool already parallelises across scenarios. `dc`, `ac` and `opf` scenarios (in
  sweeps and in `tune`) solve on the kernels unless `inputs` sets `engine: pypsa`, even when the process default is
  PyPSA (`CHATLMP_ENGINE=pypsa`): the kernels are many times faster per map click
  ([approximations.md](approximations.md) "Engine defaults"), and ten workers each holding a PyPSA solve copy
  of a large case would need several GB ([pypsa.md](pypsa.md) "Speed and memory").
- **Results** go to `$CHATLMP_DATA/runs/<run-id>/`: `scenarios.parquet` (one row per scenario: the parameter
  values, every metric, `hash` (the scenario's run hash), `state` (its snapshot id), status, `relaxed_limits`,
  `status_label`, ms) and one long table per recorded array (`bus_lmp.parquet`: scenario, bus, key, value; a NaN or
  ∞, such as an unrated branch's loading, is NULL). A listing such as `binding` is recorded by the element each row
  names (`binding.mu` → scenario, branch, key, value); a table that names no bus, branch or unit, or names one on
  several rows (SCOPF's `pair`), cannot be recorded. `sweep results <id> --sql "select …"` runs DuckDB over them
  with those names as views. Every Parquet file of the run carries the case's notice in its own key-value metadata
  (`notice`).
- **Statuses.** A scenario is `ok`, `relaxed` (an `opf` or `scopf` that balanced only by relaxing branch limits at
  their penalty: `relaxed_limits` counts them, `status_label` is the command's own status, "Optimal (3 limits
  relaxed at penalty)", and its prices carry the penalty), `diverged` (an AC solve), `failed` or `cancelled`. The
  run counts each apart (`ok`, `relaxed`, …), and `sweep summarize`'s statistics and the Runs page's chart are over
  `ok` scenarios only, saying how many relaxed ones they leave out.
- **Resumable and cached.** The run id is the hash of the spec (its parameters in the order given, which lays out
  the points; not its `name`, `cache` switch or `max_scenarios`), the case as resolved, the engine and, for a
  command whose result depends on data beyond the case (`timeseries`), each scenario's stamp of that
  data. Running a finished sweep again returns its stored result; a cancelled or lost one resumes, skipping the
  scenarios it solved and solving its failed ones again (a retried scenario's row replaces its failure); every
  scenario is also cached by its own hash, so another sweep that shares scenarios re-solves none of them.
  `--no-cache` re-solves every scenario and refreshes the cache; `cache: false` in the spec re-solves every scenario
  and writes nothing to the cache. A cancel lands within one chunk of scenarios (one scenario for a long command
  such as `n1` or `timeseries`), and a scenario that sees it mid-solve (each one checks the sweep's cancel) is marked
  `cancelled` and solved again on resume: the result counts it under `cancelled`, not `done`, and the run is
  `partial` and its job `cancelled`. Each scenario has its own directory, `scenarios/<n>/` in the run
  directory, where a time series writes its hours. However a run was interrupted, each scenario and each recorded
  element reads once.
- `sweep results` runs DuckDB in a sandbox: exactly one SELECT (which includes DESCRIBE, SHOW and SUMMARIZE; not
  EXPLAIN, whose ANALYZE form runs what it wraps), over views of the run's Parquet results that the tool opened
  itself, with no file access at all (not the results' own files, not `job.json`), no network and no extensions. `jobs resume` refuses a run whose `job.json` names a command its id does not (`sw-` is
  `sweep.run`).
- `sweep summarize <id>` gives each metric's spread and its slope and R² against each parameter, and for
  recorded arrays the elements that move most and their slope: "where prices move".

### Metric selectors

`summary.max_loading` (a scalar of the result), `opf.lambda`, `atc.fcitc`, `bus.lmp[5001]` (a bus by external number),
`branch.loading[1834]` (a case row) or `branch.p[5001-5002-1]`, `gen.p[12]`, any element by its name (`gen.p[my-ccgt]`,
`branch.p[pecos-tie]`; null in a scenario that removed it), and the reductions
`max(branch.loading)`, `min(bus.vm)`, `mean(bus.lmp)`, `sum(gen.p)`, `std(bus.lmp)` and `absmax(branch.p)` (the
largest magnitude). An element that is neither in the network nor added by the spec's edits is `invalid_input` when the
sweep or tune is planned; one that a scenario's edits remove is null in that scenario. `chatlmp schema <command>`
lists each command's scalars and tables.

## Tuning

```yaml
# examples/tune/fit-impedance.yaml: which reactance makes the solved network carry an observed flow?
name: fit-eastland-gordon
case: texas2k
command: dc
edits:
  - {op: branch_impedance, branch: 2755, x_scale: $xs}  # Eastland 345 – Gordon 345 #1
parameters:
  xs: {bounds: [0.5, 2.5], x0: 1.0}
objective:
  match:                           # weighted least squares against targets
    - {metric: "branch.p[2755]", target: 551.0, weight: 1}
  # or  minimize: summary.max_loading   |   maximize: …
  # or  root: {metric: "branch.loading[2947]", target: 100}   (where it crosses the target)
method: auto     # auto | least_squares | bounded | Powell | Nelder-Mead | L-BFGS-B | differential_evolution | brentq
max_evals: 60
# seed: required for differential_evolution; diff_step: the finite-difference step of least_squares (1e-2)
```

The spec is a file path, the spec itself as YAML or JSON text (`chatlmp tune run '{"name": …}'`), or an object
over MCP. Parameters cannot be named `eval`, `objective`, `status`, `relaxed_limits`, `status_label`, `cached`, `ms`
or `state` (the columns of `evaluations.parquet`). `case`, `snapshot` and `edits` go at the top level of the spec, as in a sweep; under `inputs` they are refused
(`invalid_input`), since each evaluation's target would replace them. `auto` picks brentq for a root, least squares for a match, a bounded scalar search for one parameter and Powell
otherwise: OPF objectives are piecewise linear in their inputs, so derivative-free methods are the default.
`examples/tune/first-overload.yaml` finds the Coast → South transfer that first loads branch 2947 to its rating:
2,806.9 MW in 6 DC solves (`met: true`), the same as the PTDF tool's analytic first-limit capability (2,806.9 MW).

`status` is the optimiser's verdict (`converged`, `max_evals`, `cancelled`, `failed`), or `stalled` when it stopped
at its start, or one finite-difference step from it, after evaluations that did not solve. Whether the answer is
any good is `met` (match and root): every target within `met_tol` (1e-3, relative, at least that in its units) at
the best point, so a least-squares fit that converged 85 MW short says `converged` and `met: false`. An evaluation
that diverges or fails is a penalty for minimize and maximize: +inf, or a large finite value for L-BFGS-B, whose
finite differences cannot step through +inf. A tune cancelled before its first evaluation is `cancelled` with
`best: null`. An `opf` or `scopf` evaluation that relaxed branch limits at their penalty is scored (it solved), but
counted apart (`relaxed`; each such row of `evaluations.parquet` has its status `relaxed`, `relaxed_limits` and
`status_label`), and a best point that is one says so (`best.status`, `best.relaxed_limits`, `best.status_label`,
and the message): its prices carry the penalty.

Every evaluation is a solve (and, for a cached command such as `dc`, `ac` or `opf`, is cached by its scenario hash,
so a restarted tune replays for free). The
result is the best parameters, the objective, every evaluation in `evaluations.parquet`, and the best point as a
snapshot id that opens in the UI. A snapshot holds the case and edits only, so parameters used in `inputs` come back
filled in as `best.inputs`, and the first `next` line is the command that reproduces the point whole. A tune over a
command that takes no case (a plug-in's, say) has no snapshot (`best.snapshot` is null): its point is all in
`best.inputs`.
A tune's id, like a sweep's, hashes its spec, the case as resolved (for a command that takes one), the engine and,
for a command whose result depends on data beyond the case, that data's stamp at the start point, so a tune is never
answered from a finished one after its data changed. Only the start point is stamped, since a tune's later points are
not known ahead (a sweep stamps every scenario): a parameter that changes which data the command reads, such as a
time series' `start` day on a plug-in provider's data, is not covered. The objective's elements are checked when a tune runs; a
finished tune's results stay readable after its case is rebuilt. `root` with `brentq` answers "what transfer first overloads a line": it brackets
the target and bisects with real solves, AC included, to the tolerance. When the bounds do not bracket it, the
tune tries `samples` points (8) from the lower bound up and bisects inside the first sign change, so a metric that
dips and comes back still finds its first crossing; when they do, brentq returns a crossing, the first one when the
metric is monotone. The answer is brentq's own root, so a step metric (an OPF price) reports the step.

## The MCP server

`chatlmp mcp` speaks the Model Context Protocol over stdio (JSON-RPC 2.0, protocol versions 2024-11-05 to
2025-06-18). It makes no network connections; it reads and writes `$CHATLMP_DATA` like the CLI.

- **Tools** are the CLI's commands, named with underscores. Every client loads every listed tool's schema into its
  context (about 150 KB for the core's whole registry, and each plug-in adds its own), and some cap how many they pass on,
  so `tools/list` offers the **core set**:
  `guide`, `doctor`, `commands`, `schema`, `edits`, `cases_list`, `cases_show`, `snapshot_create`, `edit`, `dc`,
  `ac`, `opf`, `ptdf`, `lodf`, `n1`, `compare`, `sweep_run`, `sweep_results`, `tune_run`, `jobs_status`,
  `jobs_results`, `jobs_cancel`, with their input schemas (about 32 KB), and one **`run`** tool that runs any other
  command by name: `{"command": "hosting", "input": {"case": "texas2k"}}` (`commands` lists them; `schema` gives
  any command's input and output schemas). Each of those stays callable by its own tool name (`scopf`,
  `sens_fd`, `hosting`, …), and `chatlmp mcp --all-tools` lists each as its own tool, with its
  `outputSchema`. A few commands run only from a shell: `cases import` and `cases export` (files at paths the
  agent names), `cases fetch` (it downloads the public cases from the internet), `snapshot pull` (it calls the running UI), `jobs wait` (a long tool's `wait_s` does its work here)
  and `mcp` itself; `run` refuses them with their shell form, and `chatlmp mcp --help` lists them. Every tool returns `structuredContent`.
- **Long jobs:** start (the tool), poll (`jobs_status`), fetch (`jobs_results`).
- **Bounded:** outputs are capped (64 KB by default; `--max-bytes`).
- **Uploaded models stay sealed.** Over MCP an uploaded case is refused unless the server was started with
  `--allow-uploads`, because an agent's model may run off this machine. Chat LMP itself never sends anything.
- **Files stay near the server.** A file a tool writes at a path the agent names (`edit`'s `edits_file`,
  `compare`'s `patch_out`) must lie under the server's working directory or the agent store's `edits/` folder
  (`$CHATLMP_DATA/edits/` by default), and never inside the cases or the uploads, links followed (`refused`
  otherwise). `--allow-writes` lets tools write anywhere the user can. The CLI has no such limit: it is the user's
  own shell.
  The configs above start the server in the Chat LMP checkout (`--directory`), so a relative path lands there, not
  in the agent's project: name an absolute path under one of those folders, or start the server with
  `--allow-writes`.
- **Calls in flight together are safe.** Each `tools/call` runs on its own thread: every store file is written
  whole (a unique temp file, renamed into place), and a read-modify-write (an `edits_file` append, a snapshot, a
  patch) holds a lock on its folder, so parallel calls, and parallel CLI processes, never lose or tear a write.

[Connect your agent](#connect-your-agent) above has the config for six clients (Claude Code, Codex CLI,
Gemini CLI, Cursor, opencode, pi); any other MCP client takes the same `command`/`args` shape.

## Boundaries

- No network beyond 127.0.0.1: the CLI and MCP server solve in-process; only `snapshot pull` changes anything over
  HTTP (it reads a UI session from the local API), and `doctor` and `ui` only check that the local UI and API answer
  ([security.md](security.md)).
- Ids are never paths. A snapshot id is 12 hex digits and a run id `<prefix>-<12 hex digits>`; anything else, or
  an id whose file in the store is a link out of it, is `invalid_input` (exit 2) at every entry: the CLI, the MCP
  server and the API.
- Uploaded or licensed models stay with their upload. Snapshots, cached results and runs on an uploaded case are
  written under that upload's own directory (`$CHATLMP_DATA/uploads/<id>/agent/`, and its schematic layout in
  `uploads/<id>/work/`), never into the shared cache, and deleting the upload deletes them.
- Public data only, as everywhere in Chat LMP.

## Versioning

- The CLI and MCP surface follow the package version (`chatlmp version`). Within a minor version, commands
  and fields are only added; a removed or renamed field bumps the minor version and is listed here. While the
  package is 0.x, a change in what a result's fields mean or how they are named bumps `schema_version` instead and is
  listed under it below.
- `schema_version` in every result is the version of the output schemas (currently 2).
  - **2** (flex follow-ups): results name elements as edits do ([flexibility.md](flexibility.md), "Identity"). A
    result's `branch` and `gen` are case rows, not positions in the edited network (they differ after a `remove`), and
    `null` for an element an edit added or for none (`summary.max_loading_branch` was -1); every row that names a bus,
    branch or unit carries `key`, its component name (`<x>_key` beside `<x>_branch`, `branch_keys`, `ctg_branch_keys`,
    `gen_keys`, `ctg_gen_keys` beside lists); an N-1 outage's AC `voltage` rows give the bus number, not a position;
    `lodf` with several outages names its columns `lodf_<key>`; `compare` matches branches and units on `key` and lists
    `summary.max_loading_key`; a sweep's recorded tables gain `key`; selectors and `record:` take any column name
    (`branch.lodf_4-5-1[8-30-1]`), and a selector naming an element that is neither in the network nor added by the
    spec's edits is `invalid_input` when a sweep, tune or `sens fd` is planned; time-series `outages` take case rows
    and names. The ranked rows of an unrated case (IEEE 118, 300) are labelled from the elements ranked by flow
    (one fell back to `branch <n>`). A stored result without the rewrite (a job run by an earlier release) is shown
    as `schema_version: 1` with a `note`. The API stays positional and adds the names; a stale N-1 or SCOPF job names
    its rows from the network it ran on.
- Cached results are keyed by the engine fingerprint, so a cache never outlives the code that made it.

## Adding a command

A command is an `Op` in `packages/agent/src/chatlmp/agent/` with a name, a pydantic input model, an output model, a
function from inputs to a result frame, examples and a next-step hint. Registering it adds the CLI subcommand,
the MCP tool and the schemas at once; see `agent/ops.py`. A plug-in's commands are its own modules, named in its
`Plugin.commands` ([extending.md](extending.md#plug-ins)); `chatlmp commands` names each command's `plugin`, and
a name the core or another plug-in already has is refused at start-up.
A command that writes anything beyond its own result (a decision, a rebuild, a snapshot, a file) sets
`side_effects=True`, so no sweep or tune runs it; one whose result depends on data outside the case gives
`hash_extra` (a stamp of that data), so the run hash, and every sweep over it, follows the data. A job whose
`hash_extra` stamps each request (so no two runs share an id: a rebuild, say, which must run each time it is asked)
sets `per_request=True`:
`jobs resume` then restarts it under its own id rather than refuse it as another run. A job's runs list under its
command's name on the Runs page and in `chatlmp runs list`; `run_kind`, `run_title` and `run_label` give them a kind,
a title and a per-run label of their own (a plug-in's commands use them, so the core lists only its own kinds).
