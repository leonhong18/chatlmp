"""IESO's node registry and its matching to the rebuilt network.

| Module | What it holds |
|---|---|
| `locations` | the location-name grammar: station, level, resource, kind |
| `lexicon` | IESO's station-name rules (general spellings, no station table) |
| `electrical` | loss and congestion series as a locality: the matcher's second evidence class |
| `config` | the matcher configuration; what may and may not feed the matcher |
| `pipeline` | targets, references, the blind holdout, the gate and the pass |
| `build` | the dated registry rows |
| `sources` | reading the real inputs (read-only, takes paths) |
| `run` | the command: `python -m chatlmp_ieso.nodes.run --help` |

Everything derived from a market file or from OpenStreetMap stays out of git: the registry, the match table and the
queue are written to a folder given on the command line, and `IesoData.nodes_dir` reads the registry from
`$CHATLMP_IESO_NODES`.

Importing this package imports neither the core nor the matcher.
"""
