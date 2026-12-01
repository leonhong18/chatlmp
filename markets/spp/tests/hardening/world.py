"""The archive the hardening and ops suites run against: the synthetic world (`tests/fixtures/spp_world.py`) plus the
synthetic curve and DC-tie files in SPP's exact formats. Nothing here is a real market file."""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"
if str(FIXTURES) not in sys.path:
    sys.path.insert(0, str(FIXTURES))

EXTRA = ("SCARCITY-DEMAND-OR-20261107.csv", "SCARCITY-DEMAND-REGUP-20261107.csv", "SCARCITY-DEMAND-REGDN-20261107.csv",
         "SCARCITY-DEMAND-UNCUP-20261107.csv", "SCARCITY-DEMAND-RAMPUP-RAMPDN-20261107.csv", "DA-DC-TIEFLOW-20261107.csv",
         "RT-DC-TIEFLOW-20261106.csv")


def build(root: Path) -> Path:
    """The world under `root`, with the curve and tie fixtures beside it. Returns `root`."""
    import spp_world as W

    W.build(root)
    extra = root / "extra"
    extra.mkdir(parents=True, exist_ok=True)
    for name in EXTRA:
        shutil.copy2(FIXTURES / "spp" / name, extra / name)
    return root
