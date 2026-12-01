"""The back-cast world (`backcast_world`) with four proxy buses and the external zones that copy them, for the agent
ops and hardening suites. Everything synthetic: the proxy names follow the parameter tables (NYISO's own spellings,
`params/interchange.csv`), so the ops match them by name; their PTIDs (seven digits) and every price are invented, and
each price obeys the posted identity and the world's binding constraints."""
from __future__ import annotations

from pathlib import Path

from fixtures import backcast_world as W

PROXIES = (("PJM_GEN_KEYSTONE", 1990621), ("N.E._GEN_SANDY PD", 1990622), ("OH_GEN_PROXY", 1990623),
           ("HQ_GEN_WHEEL", 1990620))  # invented PTIDs
EXT_ZONES = {"PJM": (1990634, "PJM_GEN_KEYSTONE"), "NPX": (1990632, "N.E._GEN_SANDY PD"),
             "O H": (1990633, "OH_GEN_PROXY"), "H Q": (1990631, "HQ_GEN_WHEEL")}
DAYS = W.DAYS
FALL = W.FALL


def build(root: str | Path) -> W.World:
    return W.build(root, proxies=PROXIES, ext_zones=EXT_ZONES)
