"""MISO's public network cases, from the Chat LMP network data release: `miso-osm`, the DC slice (MISO in full, its ring
physical, the rest of the Eastern Interconnection reduced to equivalents), and `miso-ac-osm` (MISO's physical branches
only, the other areas cut at their ties with the core's DC flows fixed there; AC does not converge on it yet).

Both are approximate public reconstructions from OpenStreetMap (ODbL): OpenStreetMap's lines and plants, a placeholder
load sized to the whole Eastern Interconnection, and EIA-861 and Census data (public domain) for the footprint only. They
are built by `chatlmp_markets` into `<data dir>/markets/miso/` and read by the shared release-case provider
(`chatlmp_markets.release.cases`), which also words the notice, its verification line and the reason a case is not
available: `chatlmp markets fetch miso` (the release is published, 2026.12.01; the fetch downloads the ODbL network
release, never anything from MISO, and the reason offers it while the asset's pin is filled in,
`release.cases.released`), or a local `chatlmp markets build miso`. Neither is MISO's network model, and nothing here
reads a MISO file: the cases carry no MISO data.
"""
from __future__ import annotations

from pathlib import Path

from chatlmp_markets.release import cases as _release

ASSET = "miso"
DOCS = "docs/markets/miso.md"
TERMS = ("Topology (c) OpenStreetMap contributors (ODbL 1.0; the built network is offered under the ODbL); generators are "
         "OpenStreetMap plants and the load is a placeholder sized to the whole Eastern Interconnection; EIA-861 and "
         "Census data (public domain) are used for the footprint only. Typical parameters by voltage class; not MISO's "
         "network model.")

CASES = _release.market_cases(
    ASSET, terms=TERMS, docs=DOCS, fetch_note="nothing is downloaded from MISO",
    dc=("MISO · public reconstruction (OSM), DC slice",
        "MISO's transmission network reconstructed from OpenStreetMap with typical parameters by voltage class, the "
        "rest of the Eastern Interconnection as equivalents; OpenStreetMap plants and a placeholder load. Approximate; "
        "not MISO's model."),
    ac=("MISO · public reconstruction (OSM), physical branches only; AC does not converge yet",
        "MISO's physical branches only, typical R, X, B and ratings by voltage class; the other areas cut at their ties "
        "with the core's DC flows fixed there; OpenStreetMap plants and a placeholder load. AC does not converge on it "
        "yet. Approximate; not MISO's model."))


def verification_line(folder: Path | str | None = None) -> str:
    """MISO's verification line, as the shared reader words it (`chatlmp_markets.verify.reader`): the user's own
    `chatlmp markets verify --market miso` result, else a `verification.json` in the asset's folder
    (`<data>/markets/miso`, passed as `folder`), with what its label means; "not measured" when there is neither."""
    return _release.verification_line(ASSET, folder)


def built() -> dict:
    """`Plugin.built` entries: each case is built when its release files are unpacked here."""
    return _release.built(CASES)


__all__ = ["ASSET", "CASES", "DOCS", "TERMS", "built", "verification_line"]
