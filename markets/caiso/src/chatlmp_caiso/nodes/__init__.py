"""CAISO's dated node registry and the match of its pricing nodes to the rebuilt network, built on your machine from your
own files (nothing of it ships with the package).

| Module | What |
|---|---|
| `names` | what a node id says: station, voltage digit, kind (no digit table ships; `digit_map` builds one from your files) |
| `config` | the lexicon and the matcher constants |
| `anchors` | constraint-id bus dictionary, station graph, EIA-860 designations and plant names, prices as locality |
| `sites` | candidate sites and the line graph from the network slice |
| `registry` | the node and aggregate rows, through this package's adapters |
| `run` | the matching pass and everything it writes (`python -m chatlmp_caiso.nodes.run`) |

Nothing derived from OSM or a market file is in git; the rows live where the run wrote them. Masked offer codes (a
masked offer is never attributed to a unit or a location) and non-public models never reach this package.
"""
from __future__ import annotations
