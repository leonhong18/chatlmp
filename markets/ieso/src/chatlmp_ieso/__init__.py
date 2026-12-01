"""Chat LMP's IESO (Ontario) market package: the plug-in `ieso`, its `Market` definition and IESO's rule modules.

The parameter tables live in `params/` next to this file; `market.build()` turns them into a
`chatlmp_markets.Market`. Importing this package does not import the core.
"""
from pathlib import Path

PARAMS = Path(__file__).resolve().parent / "params"
MARKET_ID = "ieso"  # the plug-in's name; a market's id is its plug-in's name
CURRENCY = "CAD"  # ISO 4217: every price and money figure of this market is in Canadian dollars; nothing is converted
