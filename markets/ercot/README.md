# chatlmp-market-ercot

Chat LMP's public ERCOT case, `ercot-osm`: the ERCOT transmission network reconstructed from OpenStreetMap, with
generators from EIA-860, one hour's load and the ties' schedules from EIA-930, and line ratings by owner and voltage
class from FERC Form 1 (via PUDL, CC-BY-4.0). It plugs into Chat LMP through the `chatlmp.plugins` entry point; the
core installs and runs without it. It is a case package, not a `markets` market: the shared layer's `chatlmp markets
list|guide|verify` do not cover it. With the shared markets layer installed it also registers the builder of the data
release's `ercot` asset (`release.py`). That asset is published in the data release 2026.12.01: `chatlmp markets fetch
ercot` downloads it, checks it against its pinned SHA-256 and unpacks the case, whose notice then carries the packed
verification's label ("matched", with what it means).

> **An approximate public reconstruction.** Built from public sources only. It is not ERCOT's network model, which is
> confidential, and ERCOT has not reviewed or endorsed it. Do not use it for operational, planning, investment or
> trading decisions. What was matched and verified, with the measured figures, is in
> [`verification.json`](verification.json) and the guide page `docs/markets/ercot.md` in the repository. Matched means
> the case is consistent with the public data it was built from (OpenStreetMap's lines, EIA's generators, EIA-930's load
> and interchange); it does not mean its topology, impedances, ratings, flows or prices match ERCOT's.

## Install and build

From the repository root:

```
uv sync --package chatlmp-market-ercot                         # the core plus this package
uv run --package chatlmp-market-ercot chatlmp markets fetch ercot               # the published case; or build it:
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot inputs     # what is missing, and where to get it
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot outline cb_2025_us_state_500k.zip
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot build --source <your .osm.pbf or .gpkg>
uv run --package chatlmp-market-ercot python -m chatlmp_market_ercot verify     # writes $CHATLMP_DATA/markets/verification/ercot.json
uv run --package chatlmp-market-ercot chatlmp dc --case ercot-osm               # or ac, opf
```

The build and its extract live in `$CHATLMP_DATA/market-ercot/`; `ercot-osm` opens whichever of that build and an
installed release asset was written last, and `build` says which. The inputs, where each goes, how to get each and its
terms: `docs/markets/ercot.md`. Two of them are optional for a build, the Census county population estimates and
PUDL's FERC Form 1 table, but the published figures and the "matched" label were measured with both (`inputs` lists
them and what changes without each). No ERCOT data file is shipped, and the case reads none (`verify --prices` reads ERCOT
price reports you download yourself, on your machine). The built network is a derived database of OpenStreetMap,
offered under the ODbL 1.0, never in git. The DAM back-cast and the day-ahead forecast also read ERCOT's public reports
from files you download yourself, on your machine: [`docs/dam.md`](docs/dam.md).

## Tests

```
uv run --package chatlmp-market-ercot pytest markets/ercot/tests
```

They run offline on invented fixtures. One of them also checks the package against a list of words kept outside the
repository, when `CHATLMP_PRIVATE_WORDS` names that file (one regular expression per line); without it, it is skipped.

## Licence

Code: Apache-2.0, like the core. Built network data: ODbL 1.0 (© OpenStreetMap contributors).
