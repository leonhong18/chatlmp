# Chat LMP documentation

Chat LMP is a local-first power-flow studio: AC and DC power flow, full AC N-1, PTDF/LODF/OTDF, DC-OPF and
security-constrained dispatch, transfer capability and hosting, and hourly time series, on public test cases
(Texas2k, IEEE 118 and 300) and the models you import. It runs on 127.0.0.1 and has three front doors on one engine:
a map UI, the `chatlmp` CLI and an MCP server for agents. Plug-in packages can add cases, commands, views and tools
([extending.md](extending.md#plug-ins)).

## Start here

| You are | Read |
|---|---|
| new to the tool | [Getting started](guide/getting-started.md): install, `scripts/dev`, a first case and a first solve; then [ten minutes on Texas2k](guide/texas2k-tutorial.md) |
| a power engineer or trader | [Concepts](guide/concepts/index.md), then the [tool tutorials](guide/tools/index.md) |
| an agent, or writing one | [docs/agents.md](agents.md), then the [CLI](reference/cli.md) and [MCP tool](reference/mcp.md) references |
| extending the code | [Architecture](architecture.md), then [extending.md](extending.md) |
| after a market (ERCOT, PJM, MISO, SPP, NYISO, CAISO, IESO) | [Markets](markets/index.md): the market packages, what each case is and is not, and their data's terms |
| deciding between Chat LMP and plain PyPSA | [Chat LMP or plain PyPSA?](why-not-plain-pypsa.md) |
| stuck | [Troubleshooting](guide/troubleshooting.md) · [FAQ](guide/faq.md) · [Glossary](guide/glossary.md) |

## The guide

- **[Getting started](guide/getting-started.md)** · **[Ten minutes on Texas2k](guide/texas2k-tutorial.md)**
- **[Concepts](guide/concepts/index.md)**:
  [cases](guide/concepts/cases.md) ·
  [edits and snapshots](guide/concepts/edits-and-snapshots.md) ·
  [power flow](guide/concepts/power-flow.md) ·
  [contingencies](guide/concepts/contingencies.md) ·
  [OPF and SCOPF](guide/concepts/opf-and-scopf.md) ·
  [sensitivities](guide/concepts/sensitivities.md) ·
  [sweeps and tune](guide/concepts/sweeps-and-tune.md) ·
  [data and provenance](guide/concepts/data-and-provenance.md)
- **[Tools and views](guide/tools/index.md)**, one tutorial each:
  [Network view](guide/tools/network-view.md) ·
  [Solve](guide/tools/solve.md) ·
  [Outage](guide/tools/outage.md) ·
  [Build](guide/tools/build.md) ·
  [Transfer](guide/tools/transfer.md) ·
  [Hosting](guide/tools/hosting.md) ·
  [Contingency](guide/tools/contingency.md) ·
  [OPF](guide/tools/opf.md) ·
  [Time series](guide/tools/timeseries.md) ·
  [Lab](guide/tools/lab.md) ·
  [Open case…](guide/tools/open-case.md) ·
  [Runs](guide/tools/runs.md)
- **[Troubleshooting](guide/troubleshooting.md)** · **[FAQ](guide/faq.md)** · **[Glossary](guide/glossary.md)**

## Reference

Generated from the code by `scripts/gen_reference.py`, so it is always the current surface
([index](reference/index.md)):

- [CLI](reference/cli.md): every command, flag, default, example and exit code
- [MCP tools](reference/mcp.md): every tool's input and output fields ([mcp-tools.json](reference/mcp-tools.json) is
  the `tools/list` payload)
- [HTTP API](reference/http.md): every endpoint the UI uses ([openapi.json](reference/openapi.json)); the session
  model and payload shapes are in [api.md](api.md)

## Architecture

[architecture.md](architecture.md): the components (solver, agent layer, server, UI, docs) and how each installs and
tests alone, the module map, how a request flows from the UI, the CLI and MCP to the engine,
the engines (the PyPSA Network and the kernels), the data directories, the environment variables and the extension
points.

## Deep dives

| Doc | What's in it |
|---|---|
| [agents.md](agents.md) | the agent interface: targets, edits, snapshots, jobs, sweeps, tuning, the MCP server |
| [agent-bench.md](agent-bench.md) | the agent benchmark: how agents of different sizes do with only the CLI and its help (generated) |
| [runs.md](runs.md) | the Runs page: what agents ran, the command to run it again, opening it on the map |
| [compare.md](compare.md) | two states of one case side by side, and the edit patch between them (`--edits-file`) |
| [flexibility.md](flexibility.md) | adding, removing and setting buses, branches, units and loads as edits |
| [pypsa.md](pypsa.md) | the case model as a PyPSA Network, the two engines and how they agree, what PyPSA lacks |
| [why-not-plain-pypsa.md](why-not-plain-pypsa.md) | Chat LMP or plain PyPSA: what each gives, measured |
| [scopf.md](scopf.md) | security-constrained dispatch with reserves: the model, constraint generation, penalties, AS, validation |
| [n11.md](n11.md) | N-1-1: the second outage after the worst first ones, screened by rank-2 updates |
| [voltage-controls.md](voltage-controls.md) | tap changers and switched shunts from an imported model, on either engine |
| [hosting.md](hosting.md) | transfer capability with contingencies (FCITC) and the hosting heatmap |
| [timeseries.md](timeseries.md) | the hourly time series: each hour's topology and inputs, vintages, warm starts |
| [import.md](import.md) | opening your own model: formats, importers, placement, verification |
| [approximations.md](approximations.md) | the lab: every shortcut, its error, speedup and verdict |
| [osm-region.md](osm-region.md) | building a region's network from OpenStreetMap: the config, the cleaning rules, what the case is and is not |
| [data.md](data.md) | every dataset, its location, source and terms; modelling choices that change numbers |
| [security.md](security.md) | the security model: local only, what the API checks, allowing another origin |
| [testing.md](testing.md) | the test suite, one component's tests, its data sandbox and leak guard, the e2e smoke |
| [ci.md](ci.md) | what CI runs on every pull request and nightly, on which data, how to reproduce it locally |
| [api.md](api.md) · [extending.md](extending.md) | the REST/WebSocket API; adding cases, tools, pages and experiments |
| [docs-site.md](docs-site.md) | this site: building it locally, the strict build, the link check, the GitHub Pages deploy |

## For agents: machine-readable entry points

```
uv run chatlmp commands          # every command, one line each (JSON)
uv run chatlmp schema opf        # a command's input and output JSON Schemas
uv run chatlmp edits             # the edit vocabulary
uv run chatlmp mcp               # the MCP server on stdio
```

The same surface as files: [reference/mcp-tools.json](reference/mcp-tools.json) (every tool and its schemas) and
[reference/openapi.json](reference/openapi.json) (the HTTP API).
