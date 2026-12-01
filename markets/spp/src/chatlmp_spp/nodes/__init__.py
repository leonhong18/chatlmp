"""SPP's node registry and its match to the rebuilt network, on the shared matcher (`chatlmp_markets.nodes`).

| Module | What it holds |
|---|---|
| `registry` | the dated node and aggregate registry, read through this package's adapters |
| `enode` | which EMS station an ENODE names |
| `lexicon` | SPP's name rules, by hand |
| `facilities` | station adjacency from constraint and flowgate text |
| `anchors` | what EIA-860 says about where a generator's station is |
| `sites` | the candidate sites and line graph, from a network slice and its core |
| `config` | the matcher's settings on the shared auto-accept rule |
| `match` | targets, the order of work, what is accepted and what is queued |
| `run` | the command that reads the user's own files and writes the results |

The package holds no node, station or pnode data: every name comes from the registry and flowgate files the user
downloaded, and results stay out of this repository (a run writes to the folder it is given). Masked offer codes never
enter, and the published PSS/E bus numbers are not read, so they cannot be joined to anything.
"""
