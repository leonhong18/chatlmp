#!/usr/bin/env bash
# Cut a Texas-region basemap from the North America Grid Protomaps archive (read-only source).
#   scripts/extract_basemap.sh <source.pmtiles>     (or $CHATLMP_BASEMAP_SOURCE)
# Output: $CHATLMP_DATA/basemap/texas.pmtiles (~415 MB, never in git). Needs the `pmtiles` CLI.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
# Settings as the app resolves them (config.py), as scripts/dev does: the settings file can name the source too.
eval "$(uv run --project "$ROOT" python -c '
import os, shlex
from chatlmp import config, legacy
print("DATA=" + shlex.quote(str(config.DATA)))
for k in {**config.FROM_SETTINGS, **legacy.ADOPTED}:  # a variable set under its earlier name, under its current one
    if k.isidentifier():
        print(f"export {k}={shlex.quote(os.environ[k])}")
')"
SRC="${1:-${CHATLMP_BASEMAP_SOURCE:-}}"
if [[ -z "$SRC" ]]; then echo "usage: scripts/extract_basemap.sh <source.pmtiles> (a North America Protomaps archive)" >&2; exit 2; fi
mkdir -p "$DATA/basemap"
pmtiles extract "$SRC" "$DATA/basemap/texas.pmtiles" --bbox=-108.5,24.5,-92.0,37.5
pmtiles show "$DATA/basemap/texas.pmtiles" | head -8
