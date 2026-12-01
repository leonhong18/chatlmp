"""PJM's node registry and the matching of its stations to the rebuilt network, run on this machine on the PJM files a
person saved. Nothing here ships a node, station or match.

- `registry`: the dated node and aggregate registry, built through this package's adapters (`data.model_files`) into a
  folder of the user's (`$CHATLMP_PJM_NODES`): the rows are derived from PJM's files and never go in git.
- `lexicons`: how PJM's 8-character EMS station names read, and the long names PJM's contingency list spells out next
  to them (generic rules; per-zone owner suffixes come from the user).
- `sources`: the public inputs as rows: the bus model and contingency list as matcher targets, the contingency station
  graph, EIA-860 node designations as anchors. Refuses masked offer codes and any non-public model.
- `network`: the sites and the physical line graph, read from a rebuilt network slice.
- `pipeline`: the matcher run: configuration, the blind holdout and gate, the placement passes, the curation queue.
- `build`: the command that runs it all from an inputs file: `python -m chatlmp_pjm.nodes.build`.

**What a match is.** A PJM station is matched to a public OpenStreetMap substation. The site's position is OSM's own,
and it stays in the user's own results; the registry's coordinate columns stay empty, because PJM treats station
coordinates as CEII and this package never asks for them.
"""
from __future__ import annotations
