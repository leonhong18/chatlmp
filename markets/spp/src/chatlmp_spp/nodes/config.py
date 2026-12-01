"""The matcher's settings for SPP, on the shared auto-accept rule (p ≥ 0.97, grade high, a name or anchor plus adjacency
or locality, blind holdout precision ≥ 99% on at least 50 accepts). Only the constants SPP's network differs on are set.

- `reach_km`: the Plains run long lines at every voltage, so one line reaches farther than the shared defaults assume.
- `primary_sources`: an OpenStreetMap plant name next to the yard names the site as its station name does.
- `blind_sources`: everything from one EIA-860 row is hidden in the holdout, including its plant name and locality; left in
  place, it would give the holdout the very record that defines the truth.
- `masked_patterns`: SPP's masked offer codes (shaped like the invented `1_ABC123`, `0_DEF456`). Nothing reads the offer files here; the pattern
  is the second lock (a masked code is never attributed to a unit, company or location).
- `BLIND` keeps the shared matcher's default code-side sources (`MatchConfig.blind_sources`, the shared layer's source
  ids) and adds EIA-860.
- `rounds`: placements spread along the published station graph, so a few more rounds than the default are useful.
"""
from __future__ import annotations

from chatlmp_markets.nodes.matcher import MatchConfig

MASKED_CODE = r"[01]_[0-9A-Fa-f]{4,}"
PRIMARY = ("osm", "osm-plant")
BLIND = (*MatchConfig.blind_sources, "eia860")  # the shared defaults, as the shared layer names them

CONFIG = MatchConfig(ref_lat=38.0, reach_km=((300.0, 250.0), (200.0, 150.0), (100.0, 100.0), (0.0, 80.0)),
                     primary_sources=PRIMARY, blind_sources=BLIND, masked_patterns=(MASKED_CODE,), rounds=8)
