# chatlmp-markets

The shared market method for Chat LMP market plug-ins: the data model, dated parameters, the timeline, price
components, the clearing core, the back-cast ladder, the node matcher and the market network builds, registered as the
Chat LMP plug-in `markets`. PJM, MISO, SPP, NYISO, CAISO and IESO (`markets/pjm`, `markets/miso`, `markets/spp`,
`markets/nyiso`, `markets/caiso`, `markets/ieso`) are each their own package on top of it; ERCOT's (`markets/ercot`) is
a case package that uses its fleet, load and verification code but defines no market of it.

It is a member of this repository's uv workspace, installed only when asked:

```
uv sync --package chatlmp-markets        # this package and the core
uv sync --package chatlmp-pjm            # the same, with PJM (or --all-packages for every package)
uv run --package chatlmp-markets pytest markets/common/tests
```

Each `uv sync` replaces what the one before installed, so name every package you want in one command
(`uv sync --package chatlmp-pjm --package chatlmp-miso`). A plain `uv sync` at the repository root still installs the
core alone. Nothing here downloads an ISO's data: each
market reads the files you save yourself under the ISO's terms. The market networks come from a separate data release,
`2026.12.01` (https://github.com/leonhong18/chatlmp/releases/tag/2026.12.01): `chatlmp markets fetch <m>` downloads a
market's asset, checks it against the SHA-256 this package pins and unpacks it. `docs/guide/markets.md` (also printed by `chatlmp markets guide`) says how to install a market and point it at data.
