"""Chat LMP markets: the shared market method, as the Chat LMP plug-in `markets` (docs/interfaces.md).

The data model is re-exported here (`chatlmp_markets.Market`, ...); importing this package does not import the core.
"""
from __future__ import annotations

from .model import *  # noqa: F401,F403
from .model import __all__ as _model_all

__all__ = list(_model_all)

# The frozen interfaces' version (docs/interfaces.md "Changing a frozen interface"): a market package may check it.
# 3: breaking by rule 2 (changed meanings, stricter checks; docs/interfaces.md "Changes", "Interface version 3");
# no name or field of version 2 was removed or renamed.
# 4: more changed meanings, stricter checks, calls that now need an
# argument (curation `actor`, a declared `masked_patterns`, `province_of`'s Ontario polygon and `collect_nyiso`'s
# `states=`, `research.read_elements`' rules) and barred research rows no longer returned
# (docs/interfaces.md "Changes", "Interface version 4").
# 5: breaking by rule 2: the network builds read public inputs only (docs/interfaces.md "Changes", "Interface
# version 5").
INTERFACE_VERSION = 5
__all__.append("INTERFACE_VERSION")
