"""IESO's matcher configuration. The auto-accept rule's thresholds are the shared ones; only what Ontario's network and
data differ on is set here.

- `CONFIG` keeps `accept`, `precision` and `min_sample` at the shared defaults (`ACCEPT` 0.97, `PRECISION` 0.99,
  `MIN_SAMPLE` 50).
- `primary_sources`: a site's name counts toward a high grade when OpenStreetMap gives it for the yard or for a plant at
  the yard.
- `site_km`: Ontario's generating stations and their switchyards can lie apart, so a rival must be farther than 3 km.
- `masked_patterns`: IESO publishes no offers, so no masked code exists to match; the matcher's guard stays on anyway
  and refuses a target of a masked origin.

**What may feed the matcher** (`ALLOWED_INPUTS`): IESO's public reports, the OpenStreetMap network and OSM plant list.
A masked offer code never does, and neither does any non-public network model. The pipeline refuses an input whose
kind is not listed, so a new source has to be added here, on purpose.
"""
from __future__ import annotations

from chatlmp_markets.nodes.matcher import MatchConfig

from .electrical import ElectricalConfig

# The shared matcher's code-side sources, held blind as it holds them, plus IESO's generator-capability names.
_SHARED_BLIND = tuple(MatchConfig.__dataclass_fields__["blind_sources"].default)
CONFIG = MatchConfig(ref_lat=46.0, site_km=3.0, right_km=2.0, pool_km=60.0, pool_n=30,
                     reach_km=((300.0, 250.0), (0.0, 120.0)), primary_sources=("osm", "osm-plant"),
                     ungraded_sources=(), blind_sources=(*_SHARED_BLIND, "gen-capability"), masked_patterns=(),
                     locality_ok_km=30.0)
ELECTRICAL = ElectricalConfig()
HOLDOUT_FOLDS = 5
HOLDOUT_SEED = 0

ALLOWED_INPUTS = frozenset({"ieso-public-report", "osm-network", "osm-plants"})
FORBIDDEN_INPUTS = frozenset({"masked-offer", "non-public-model"})


def check_inputs(kinds) -> None:
    """Refuse an input kind that is not on the allowed list (module docstring)."""
    bad = sorted(k for k in kinds if k not in ALLOWED_INPUTS)
    if bad:
        raise ValueError(f"input kind(s) {bad} may not feed the matcher: allowed are {sorted(ALLOWED_INPUTS)}")


__all__ = ["CONFIG", "ELECTRICAL", "HOLDOUT_FOLDS", "HOLDOUT_SEED", "ALLOWED_INPUTS", "FORBIDDEN_INPUTS", "check_inputs"]
