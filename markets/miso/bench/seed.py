"""Write the synthetic MISO world the benchmark tasks read: `uv run python bench/seed.py <data dir>` files it under
`<data dir>/miso/` (the archive and the masked-supply packages; never real files), where the package reads them by
default."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests" / "fixtures"))

import miso_world as W  # noqa: E402


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print("usage: python bench/seed.py <data dir>")
        return 2
    root = Path(argv[0]) / "miso"
    world = W.build()
    W.write(world, root / "archive", root / "masked-supply")
    print(f"seeded {[d.isoformat() for d in world.dates]} under {root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
