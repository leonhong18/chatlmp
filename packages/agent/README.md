# chatlmp-agent

Chat LMP's agent layer: one command registry (`chatlmp.agent.ops`), rendered as a CLI, as an MCP server on stdio and
as JSON Schemas, with the parts an agent needs around it: targets (a case, a snapshot, edits), background jobs, the
run index, sweeps, tuning, snapshots and compare. Every command is a real solve by the solver below it, and every
result follows one output contract. It sits second in the component order solver ← agent layer ← server ← UI: it
depends on the solver (`chatlmp-solver`), and the server (`chatlmp-server`) builds on it. Its import name is
`chatlmp.agent`; the skill at [skills/chatlmp/SKILL.md](../../skills/chatlmp/SKILL.md) (in the repository, not in the
wheel) and the prompts in `examples/agent-prompts/` are the no-MCP path to the same commands.

## Install

Until the distributions are on PyPI, name the solver in the same command:

```
uv pip install --no-sources packages/solver packages/agent   # or: pip install packages/solver packages/agent
```

Inside the repository's workspace, `uv sync` installs every component editable. This distribution declares no console
script: installed alone, the CLI is `python -m chatlmp.agent …`. The `chatlmp` command is declared by the root
distribution, the full product: `uv tool install --from <checkout> chatlmp`.

## Data

Commands read cases from `$CHATLMP_DATA` through the solver (the public sample cases come from
`scripts/fetch_cases.py`: [docs/data.md](../../docs/data.md)). Jobs, the result cache and snapshots are written under
`$CHATLMP_AGENT_DATA`, which defaults to `$CHATLMP_DATA`. `cases import` opens a model file from disk as an uploaded
case ([docs/import.md](../../docs/import.md)).

## Use it

From a shell (installed with the product, write `chatlmp` in place of `python -m chatlmp.agent`):

```
python -m chatlmp.agent guide                        # how it works, one page
python -m chatlmp.agent commands                     # every command, one line each
python -m chatlmp.agent dc --case ieee118 --limit 3  # DC power flow: summary and the three most loaded branches
python -m chatlmp.agent opf --case ieee118 --format table
python -m chatlmp.agent dc --case ieee118 --edit "branch_status branch=6 on=false"
python -m chatlmp.agent schema opf                   # the input and output JSON Schemas
python -m chatlmp.agent mcp                          # the MCP server on stdio (--all-tools, --allow-uploads)
```

An MCP client starts the server with the same command and arguments; [docs/agents.md "Connect your
agent"](../../docs/agents.md#connect-your-agent) has the configuration for six clients. From Python, a command runs
through the registry, with the cache and the provenance block:

```python
from chatlmp.agent.ops import run_op

out = run_op("opf", {"case": "ieee118"})
print(out["status"], out["lambda"])                 # Optimal 39.491
out = run_op("dc", {"case": "ieee118", "edits": ["branch_status branch=6 on=false"], "limit": 3})
```

## Tests

```
uv run pytest tests --component agent   # in the workspace
pytest tests                            # in an environment holding only the solver and the agent layer
```

The second runs the solver's and the agent layer's tests and leaves out the modules it cannot run (the server's, and
the docs' and the product's, which need everything), naming them in its summary. The
test-only dependencies are the `dev` dependency group: pytest and jsonschema (each command's output is validated
against its own schema). The agent hardening suites, marked `hardening`, run real CLI and MCP processes at once
([docs/testing.md](../../docs/testing.md#the-agent-hardening-suites)).

## Public interface

- **The command line and the MCP tools**, and the output contract they share: JSON on stdout, compact by default, a
  `provenance` block on every result, typed errors with a `fix` and meaningful exit codes
  ([docs/agents.md "Output conventions"](../../docs/agents.md#output-conventions)). The generated
  [CLI](../../docs/reference/cli.md) and [MCP tool](../../docs/reference/mcp.md) references list every command,
  flag and field. `mcp.CORE` is the tool set listed by default; every other command is callable by name and through
  the `run` tool.
- **`chatlmp.agent.ops`**: `Op` and `register` (a new command: its CLI flags, MCP tool and schemas follow from it;
  [docs/agents.md "Adding a command"](../../docs/agents.md#adding-a-command)), `Input` and `Output` (the models a
  command's input and output derive from), `evaluate` and `run_op` (run one).
- **`chatlmp.agent.target`**: `resolve`, a case or snapshot with its edits; **`chatlmp.agent.patch`**, the edit-patch
  format ([docs/compare.md](../../docs/compare.md)).
- **`chatlmp.agent.jobs`**, **`runs`**, **`sweep`** and **`tune`**: background jobs, the run index the Runs page and
  `runs …` read ([docs/runs.md](../../docs/runs.md)), sweeps and tuning.
- **`python -m chatlmp.agent`**: the CLI where the `chatlmp` command is not installed.

A plug-in adds commands as modules named in its `Plugin.commands` (entry-point group `chatlmp.plugins`;
`CHATLMP_PLUGINS=` loads none). The modules `chatlmp.agent.errors`, `hashing`, `frame`, `identity`, `store`,
`testhooks` and `bundled_examples` are the solver's `chatlmp.base.*` and `chatlmp.bundled` under their earlier names:
the same module objects.

## See also

The repository's [README](../../README.md), and [docs/architecture.md "Components"](../../docs/architecture.md#components)
for how the components fit together. The component below is the [solver](../solver/README.md); the one above is the
[server](../server/README.md).
