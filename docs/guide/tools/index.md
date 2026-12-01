# Tools and views

*Part of the [Chat LMP documentation](../../index.md).*

Chat LMP has two views, Network and Runs, and the Network view has a rail of nine tools on the left. Press a tool's
key (or click its rail button) to open its panel; another tool's key switches to it. Every tool works on the open
case with its edits, so an outage you open in one tool is in force in all of them. Press `?` for the keyboard map:
tools the open case does not offer are dimmed there, with the cases they need.

Every tool below works on a case with a network: Texas2k, IEEE 118 and 300, or a model you open. A plug-in package
can add cases, views and tools of its own ([extending.md](../../extending.md#plug-ins)); the rail shows only the tools
the open case supports.

## Tools (Network view)

| Tool | Key | What it answers | Page |
|---|---|---|---|
| Solve | S | DC or AC power flow with reactive limits; contours; wind, load and cost scenario | [solve.md](solve.md) |
| Outage | O | Open or close a branch and see where its flow goes | [outage.md](outage.md) |
| Build | Z | Add or remove a unit, load, bus, line or transformer on the map, and see what it did | [build.md](build.md) |
| Transfer | T | PTDF of a source→sink transfer, and its transfer capability with N-1 (FCITC) | [transfer.md](transfer.md) |
| Hosting | X | How much generation or load every bus can take before any N-1 violation | [hosting.md](hosting.md) |
| Contingency | C | Full AC N-1 over every outage (or an imported list), ranked by the violations caused and the load cut off | [contingency.md](contingency.md) |
| OPF | P | DC-OPF: λ, LMPs, binding constraints; security-constrained mode with reserves | [opf.md](opf.md) |
| Time series | J | A SCOPF for every hour of a day, each on that hour's topology, from hourly load, wind and solar inputs | [timeseries.md](timeseries.md) |
| Lab | L | Every shortcut the engine may take, its measured error and speedup, on or off | [lab.md](lab.md) |

**Open case…** (the upload button beside the case name, the welcome view, or the command palette `/`) imports
your own model: see
[open-case.md](open-case.md).

## Views

| View | Key | What it shows | Page |
|---|---|---|---|
| Network | N | The map and the tools above for the open case; the inspector, command palette, themes and undo | [network-view.md](network-view.md) |
| Runs | R | What agents ran: jobs, sweeps, tunes and snapshots, live, with the command to run each again and Open in Network view | [runs.md](runs.md) |

## Which tool for which question

- *Is anything overloaded right now?* [Solve](solve.md), then the top bar's Max loading and Violations.
- *What if this line trips?* [Outage](outage.md) for one; [Contingency](contingency.md) for all of them.
- *What if a plant, a load or a new line were here?* [Build](build.md).
- *How much can move from West to Houston?* [Transfer](transfer.md).
- *Where can a 500 MW plant or a data centre connect?* [Hosting](hosting.md).
- *What does energy cost at each bus, and why?* [OPF](opf.md); with N-1 security, its Security-constrained mode.
- *How do prices move through a day, hour by hour?* [Time series](timeseries.md).

Every tool but the Lab is also a CLI command and an MCP tool: each page ends with "From an agent", and the full lists are in the
[CLI reference](../../reference/cli.md) and the [MCP reference](../../reference/mcp.md).

## See also

- [Getting started](../getting-started.md)
- [Concepts](../concepts/index.md)
- [Edits and snapshots](../concepts/edits-and-snapshots.md)
- [Glossary](../glossary.md)
