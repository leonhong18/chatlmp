"""The generic market ops: `markets.*`, each taking `--market <id>`.

`markets.py` registers them with the core's op registry when the core imports it (`Plugin.commands`); `common.py`
holds what they share: resolving the market and its data, refusing with the reason, file stamps for `hash_extra`, and
the provenance block. The Markets view reads the same ops through `chatlmp_markets.api` (one route), so the CLI, MCP
and the UI stay one surface.
"""
