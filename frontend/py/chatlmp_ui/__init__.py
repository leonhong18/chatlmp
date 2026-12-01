"""Chat LMP's built UI: `dist/`, the static bundle the server (chatlmp-server) serves at `/` when this package is
installed beside it (`chatlmp.config.ui_dist` finds it; nothing imports it). See frontend/README.md."""
from pathlib import Path

DIST = Path(__file__).with_name("dist")
