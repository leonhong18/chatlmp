"""CAISO's naming rules and the matcher's constants (`chatlmp_markets.nodes`).

**The lexicon.** A node token is an abbreviation of up to 8 characters (invented examples: `ALMEND`, `WILLOWBK`); an OSM
site spells the station out (`Almendra Substation`, `Willow Brook`). `expand` writes out the words that appear in OSM names and in outage text; a
name is compared after them. Utility owners (`SCE`, `PG&E`) are dropped because they are not part of the station's
name. `suffixes` lets a unit digit go (the invented `QUILLVLE1` also stands for `QUILLVLE`).

**The configuration.** The auto-accept rule is the shared one (p ≥ 0.97, a grade of high, two independent evidence classes,
no voltage contradiction, and a blind holdout at ≥ 99% on ≥ 50 accepts), unchanged here:

- `blind_sources` adds `eia860`: EIA-860 is what the reference placements come from, so the blind holdout hides every
  anchor and name from it, and measures the pass on names, prices and the constraint graph alone.
- `masked_patterns` matches CAISO's masked bid identifiers (the numeric `RESOURCEBID_SEQ` and `SCHEDULINGCOORDINATOR_SEQ` of
  `PUB_BID`), which `Matcher` refuses: a masked offer is never attributed to a unit or a location. No target is built
  from a bid file in the first place.
- Reach, site separation and voltage tolerance are the shared defaults.

`KV_CLASSES` adds CAISO's 287 and 60 kV to the shared classes: 60 kV is the sub-transmission voltage of much of PG&E, and it
is more than 12% from 69 kV, so without its own class those buses would have no class at all.
"""
from __future__ import annotations

from chatlmp_markets.nodes.graph import KV_CLASSES as SHARED_CLASSES
from chatlmp_markets.nodes.lexicon import STATION_WORDS, Lexicon, Lexicons
from chatlmp_markets.nodes.matcher import MatchConfig

KV_CLASSES = tuple(sorted({*SHARED_CLASSES, 287.0, 60.0}, reverse=True))
MASKED_PATTERNS = (r"[0-9]{6,}",)  # PUB_BID's masked sequences; no real station name is all digits (tests/test_nodes.py)
OWNERS = ("SCE", "PG AND E", "PGE", "SDG AND E", "SDGE", "SMUD", "LADWP", "BPA", "APS", "NVE")
EXTRA_WORDS = ("GENERATING STATION", "GENERATING", "GENERATION", "POWERHOUSE", "POWER HOUSE", "CONVERTER", "CONVERTOR", "CABLE TERMINAL",
               "TERMINAL", "COGENERATION", "COGEN", "PROJECT", "HYDROELECTRIC", "HYDRO")
EXPAND = {"MTN": "MOUNTAIN", "MT": "MOUNT", "JCT": "JUNCTION", "JT": "JUNCTION", "JUNCT": "JUNCTION", "RD": "ROAD", "CYN": "CANYON",
          "VLY": "VALLEY", "CRK": "CREEK", "SPG": "SPRINGS", "SPGS": "SPRINGS", "LK": "LAKE", "HTS": "HEIGHTS", "FT": "FORT", "ST": "SAINT"}
LEXICON = Lexicon(owner="caiso", drop=STATION_WORDS + EXTRA_WORDS + OWNERS, expand=EXPAND, suffixes=tuple("123456789"), min_stem=4)
LEXICONS = Lexicons(default=LEXICON)
EIA860_SOURCE = "eia860"  # anchors and names from EIA-860 start with this
# the shared code-side blind sources, plus EIA-860's (module docstring)
CONFIG = MatchConfig(blind_sources=(*MatchConfig().blind_sources, EIA860_SOURCE), masked_patterns=MASKED_PATTERNS)
PRICE_SOURCE = "prices"  # the locality from the published components

__all__ = ["KV_CLASSES", "MASKED_PATTERNS", "EXPAND", "LEXICON", "LEXICONS", "CONFIG", "EIA860_SOURCE", "PRICE_SOURCE"]
