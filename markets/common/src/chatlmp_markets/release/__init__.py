"""The market network release: ODbL assets fetched by checksum, or built locally, unpacked under `$CHATLMP_DATA/markets`.

One asset per market (`pjm`, `miso`, `spp`, `nyiso`, `caiso`, `ieso`, `ercot`) plus the two interconnection cores
(`east`, `west`), each a `chatlmp-network-<asset>-<release>.tar.gz` holding one top folder `<asset>/` with its
`asset.json`, `ATTRIBUTION.md` and `cases/<case>/`, a market's `verification.json` and a core's `network-checks/`
(docs/markets/data.md has the format). A market package finds its case with `case_dir("pjm-osm")`, and the verifier
the build's N1-N4 checks with `network_checks_file("pjm")`; `fetch` downloads and checks an asset, `build` makes one
from the user's own OpenStreetMap file (`build_command(asset)` is its command line), `pack` writes assets and their
pins from build folders. `chatlmp markets fetch|build` are the same functions as ops (`commands.py`), and
`python -m chatlmp_markets.release` runs them before a plug-in registers those.

Importing this package is cheap (standard library and `chatlmp.config`); the builders load only when `build` runs.
"""
from __future__ import annotations

from .builder import build
from .layout import (ASSETS, FORMAT, LAYOUT, LICENCE, SOURCES, Part, ReleaseError, asset_dir, asset_info, build_command,
                     case_dir, data_root, network_checks_file, notice, pins, register_asset, register_builder, status)
from .packer import pack
from .unpack import fetch, install

__all__ = ["ASSETS", "FORMAT", "LAYOUT", "LICENCE", "SOURCES", "Part", "ReleaseError", "asset_dir", "asset_info", "build",
           "build_command", "case_dir", "data_root", "fetch", "install", "network_checks_file", "notice", "pack", "pins",
           "register_asset", "register_builder", "status"]
