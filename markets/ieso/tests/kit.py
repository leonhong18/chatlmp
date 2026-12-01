"""What the agent-contract and hardening tests share: the synthetic world on disk (invented prices in IESO's formats;
nothing here comes from a real file) and the process environment."""
from __future__ import annotations

from pathlib import Path

import synthetic as S
import synthetic_backcast as W

PLUGINS = "chatlmp_markets.plugin,chatlmp_ieso.plugin"
DAYS = list(W.DAYS)
ZONAL_DAY = "2026-11-06"  # the day `synthetic.fixtures()` has a zonal price and limits for


def write_world(root: Path, *, shadow: bool = True) -> None:
    """Three days of prices and constraints, with one day of zonal price, intertie limits and the Global Adjustment."""
    W.write(root, shadow=shadow)
    fixtures = S.fixtures()
    for name in ("PUB_DAHourlyOntarioZonalPrice_20261106.xml", "PUB_GlobalAdjustment_202611.xml",
                 "PUB_DAIntertieSchedLimits2_20261106.xml"):
        (root / name).write_bytes(fixtures[name].encode("utf-8"))


def env(files: Path | None, **extra: str) -> dict:
    """A subprocess's environment with this market loaded; `files` is what `$CHATLMP_IESO_FILES` names."""
    from conftest import sandbox_env

    return sandbox_env(CHATLMP_PLUGINS=PLUGINS, **({"CHATLMP_IESO_FILES": str(files)} if files is not None else {}),
                       **extra)


# The ops with inputs that answer on the synthetic world, in the shape `chatlmp` takes them.
OPS = {
    "markets.list": ["--market", "ieso"],
    "markets.guide": ["--market", "ieso"],
    "markets.decompose": ["--market", "ieso", "--day", "2026-11-06", "--limit", "5"],
    "markets.constraints": ["--market", "ieso", "--day", "2026-11-06"],
    "markets.losses": ["--market", "ieso", "--limit", "5"],
    "markets.sf": ["--market", "ieso", "--limit", "3"],
    "markets.params": ["--market", "ieso", "--prefix", "caps.", "--limit", "3"],
    "markets.backcast": ["--market", "ieso", "--rung", "E0", "--days", "3"],
    "ieso.interties": ["--start", "2026-11-06", "--days", "3", "--limit", "5"],
    "ieso.oemp": ["--lfda", "1.25", "--limit", "5"],
    "ieso.import": ["--files", "/no-such-folder/PUB_DATotals_20261106.xml"],  # refused per file, nothing written
}
