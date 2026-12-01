# Ten minutes on Texas2k

*Part of the [Chat LMP documentation](../index.md).*

One study, three ways: in the UI, from the `chatlmp` CLI and over MCP. You open Texas2k, solve it, take a 345 kV
line out, see a 115 kV line overload, then fix it with an edit that removes the 345 kV line for good and adds a new
115 kV circuit. Everything here runs on the public test cases alone, with nothing beyond 127.0.0.1 once the cases are
fetched.

Texas2k (ACTIVSg2000) is Texas A&M's synthetic 2,000-bus grid on the ERCOT footprint. It is not the real grid: its
names are real Texas towns, its lines are not.

## Before you start (2 minutes)

From a checkout, with [uv](https://docs.astral.sh/uv/) and Node.js installed:

```
scripts/dev                          # first run: uv sync, npm install, fetches Texas2k and IEEE 118/300
open http://127.0.0.1:5180
```

Or, for the CLI and MCP parts alone, without the UI:

```
uv run python scripts/fetch_cases.py   # Texas2k, IEEE 118 and IEEE 300 into the data directory
uv run chatlmp doctor --no-ui       # the data directory, which cases are available, which inputs are missing
```

`doctor` lists `texas2k`, `ieee118` and `ieee300` as available. Its `inputs` list has one optional input, the
basemap ([data.md](../data.md#basemap)); nothing below needs it.

## 1. Open and solve (2 minutes)

**UI.** The welcome view lists the cases. Click **Texas2k · ACTIVSg2000** under Start here: the case opens AC-solved. The top bar reads
load 49,776 MW, generation 50,820 MW, losses 1,044 MW, max loading 83.2% and 0 violations. Press `S` for the Solve
tool; `D` re-solves DC and `A` AC. `V` cycles the contour (voltage, angle, LMP), `K` the line colouring.

**CLI.** Run from the repo root; `uv run` needs no prior install:

```
uv run chatlmp cases show texas2k              # buses, branches, units, what the case is
uv run chatlmp ac --case texas2k --limit 3 --format table
```

```
summary.load_mw               49,775.5
summary.gen_mw                50,819.6
summary.losses_mw             1,044
summary.max_loading           83.2
summary.violations.overloads  0
summary.iterations            8
…
```

Without `--format table` every command prints one JSON document, with a `next` list of the commands that usually
follow.

## 2. Take a line out (2 minutes)

**UI.** Press `/`, type `Raymondville` and pick **Raymondville 345 – San Juan 345**: the map flies to it and the
inspector opens. Click **Open branch** (or press `O` and click the line). The network re-solves and the flows animate:
**Lyford 115 – San Juan 115** now carries 342 MW on a 149 MVA rating, 241%, the one overload. **Δ since last edit**
in the Outage panel shows where the 345 kV line's flow went. `⌘Z` puts the line back.

**CLI.** An outage is an edit. A branch is its case row (`2839`), its name or `from-to-ckt` in bus numbers; find it
by name:

```
uv run chatlmp cases show texas2k --elements branch --query "San Juan" --format table
uv run chatlmp ac --case texas2k --edit "branch_status branch=2839 on=false" --limit 1 --format table
```

```
summary.max_loading           241.3
summary.max_loading_key       1099-1116-1
summary.violations.overloads  1
…
branch  key          from  to    ckt  kv   p       loading  rating  label
  1929  1099-1116-1  1099  1116    1  115  -341.7    241.3   149.4  Lyford 115 – San Juan 115 #1
```

## 3. Remove one element and add another (3 minutes)

Opening a branch keeps it in the case. A study of a retirement or a new build changes the network itself: `remove`
takes an element out, `add_*` puts a new one in ([flexibility.md](../flexibility.md)). Here the 345 kV line is
retired and a second, heavier Lyford – San Juan 115 kV circuit is built beside the overloaded one.

**CLI.** `edit` writes each op to a plan file, after checking it; it never solves:

```
uv run chatlmp edit remove branch=1834-1835-1 --edits-file plan.json
uv run chatlmp edit add line name=lyford-sj-2 from=1099 to=1116 r=0.0076 x=0.03 b=0.018 rate=300 --edits-file plan.json
uv run chatlmp edit check --case texas2k --edits-file plan.json --format table
```

`edit check` applies the plan without solving: it lists each edit's label ("Remove Raymondville 345 – San Juan 345
#1", "Add line Lyford 115 – San Juan 115 #2 (x 0.03 pu, 300 MVA)"), what was added and removed, whether anything was
islanded (nothing here) and the plan's snapshot id. Then solve with it; every command takes the same
`--edits-file`:

```
uv run chatlmp ac --case texas2k --edits-file plan.json --limit 2 --format table
```

```
summary.max_loading           83.9
summary.violations.overloads  0
…
branch  key          from  to    ckt  kv   p       loading  rating  label
  1929  1099-1116-1  1099  1116    1  115  -122.9     83.9   149.4  Lyford 115 – San Juan 115 #1
–       lyford-sj-2  1099  1116    2  115  -245.9     83.5     300  Lyford 115 – San Juan 115 #2
```

The overload is gone: the new circuit, with half the reactance, takes two thirds of the flow. It has no case row
(`branch` is empty), so results and later edits name it by its key, `lyford-sj-2`.

**Into the UI.** Save the plan as a snapshot and open it on the map, with both edits in the undo history:

```
uv run chatlmp snapshot create --case texas2k --edits-file plan.json --label "Lyford relief"
uv run chatlmp ui <snapshot>      # prints http://127.0.0.1:5180/?snapshot=<snapshot>
```

The UI makes the same edits itself: the Build tool (`Z`) connects a new line between two stations, and the
inspector's **Remove** takes a line out ([Build](tools/build.md)). Each sends the same op the CLI does. The other way
round, **Hand this session to an agent** in the command palette (`/`) copies a command that reproduces what is on
screen.

## 4. The same over MCP (1 minute)

The MCP server exposes the same commands as tools with the same JSON Schemas ([agents.md](../agents.md)). Connect
Claude Code from the repo root (other clients: [agents.md "Connect your agent"](../agents.md#connect-your-agent)):

```
claude mcp add chatlmp -- uv run --directory "$PWD" chatlmp mcp
```

Then the agent calls the `ac` tool with the edits inline (each one the shorthand the CLI prints):

```json
{"case": "texas2k", "limit": 2,
 "edits": ["remove branch=1834-1835-1",
           "add_branch name=lyford-sj-2 from=1099 to=1116 x=0.03 r=0.0076 b=0.018 rate=300 kind=line"]}
```

Its `structuredContent` is the CLI's JSON: `summary.max_loading` 83.9, no overloads, the same two rows. The `edit`
tool takes `{"command": ["check"], "case": "texas2k", "edits": [...]}` for the check, and `snapshot_create` saves
the plan. Without an MCP client, ask any agent with a shell to run the CLI lines above; `chatlmp guide` is the
one page it needs.

## Next

- [Getting started](getting-started.md): the install in more detail, the UI's first solve and the settings file.
- [Tools](tools/index.md): N-1 over every outage (Contingency, `C`), the DC-OPF and its LMPs (`P`), transfers (`T`).
- [Concepts: edits and snapshots](concepts/edits-and-snapshots.md).
- [Build](tools/build.md) (`Z`): add and remove lines, units, loads and buses on the map.
- [Open case…](tools/open-case.md): the same study on your own model.
