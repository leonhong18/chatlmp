"""The public NYISO cases from the market network release: `nyiso-osm` (the DC slice) and `nyiso-ac-osm` (physical
branches only; AC does not converge on it yet), as the core's case providers.

Both are the shared release-case provider's (`chatlmp_markets.release.cases`): each reads its folder from the unpacked
`nyiso` asset, and the provider words the notice, its verification line and the reason a case is not available. The
release is published (2026.12.01): `chatlmp markets fetch nyiso` downloads the pinned asset, checks its sha256 and
unpacks it, and the reason offers that fetch while the asset's pin is filled in (`release.cases.released`; without
one, it says the release is not published). A local build (`chatlmp markets build nyiso --source <OpenStreetMap power
GeoPackage> --inputs <inputs.yaml>`, the repository's `docs/markets/data.md`) is the alternative, and needs a
GeoPackage the repository cannot yet make from public OpenStreetMap data alone. Nothing here is shipped: the
cases are OpenStreetMap-derived data under the ODbL and live only in the user's data directory.

These are approximate public reconstructions, not NYISO's model: typical line parameters by voltage class,
OpenStreetMap plants, a placeholder load, and areas assigned from EIA-861 and Census data. Most 138 kV circuits in New
York City and Long Island are underground cables OpenStreetMap maps poorly, so 138 kV there falls well short of the
NYISO Gold Book 2026 (Table VI-2); phase shifters are not modelled. A loaded case carries the release's notice, one
verification line (the user's own `chatlmp markets verify --market nyiso` result, else a `verification.json` in the
asset's folder, `<data>/markets/nyiso`, with what its label means; else "not measured") and the terms of its sources
in `meta`.
"""
from __future__ import annotations

from pathlib import Path

from chatlmp_markets.release import cases as _release

ASSET = "nyiso"
TERMS = ("Topology and generators (c) OpenStreetMap contributors (ODbL 1.0; the built network is offered under the "
         "ODbL); load is a placeholder, not NYISO's; EIA-861 service territories and Census Gazetteer county points "
         "(public domain) only assign buses to areas. No EIA-860 generator or EIA-930 load is placed yet. Typical "
         "parameters by voltage class; not NYISO's network model.")

OSM, AC_OSM = _release.market_cases(
    ASSET, terms=TERMS,
    dc=("NYISO · public reconstruction, DC slice (OSM)",
        "NYISO in full with its neighbours' bulk system as a physical ring and the rest of the Eastern Interconnection "
        "as DC equivalents, from OpenStreetMap with typical parameters and a placeholder load: for DC studies. "
        "Approximate; not NYISO's model."),
    ac=("NYISO · public reconstruction, physical branches only (OSM); AC does not converge yet",
        "NYISO in full with physical branches only, every other area cut at its ties with the core's flows fixed "
        "there, and a placeholder load. AC does not converge on it yet. Approximate; not NYISO's model."))
PROVIDERS = (OSM, AC_OSM)


def verification_line(directory: Path | str | None = None) -> str:
    """NYISO's verification line, as the shared reader words it (`chatlmp_markets.verify.reader`): the user's own
    `chatlmp markets verify --market nyiso` result, else a `verification.json` in the asset's folder
    (`<data>/markets/nyiso`, passed as `directory`), with what its label means; "not measured" when there is neither."""
    return _release.verification_line(ASSET, directory)


__all__ = ["AC_OSM", "ASSET", "OSM", "PROVIDERS", "TERMS", "verification_line"]
