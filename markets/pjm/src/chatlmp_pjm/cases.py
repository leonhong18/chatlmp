"""PJM's public network cases, from the Chat LMP network data release: `pjm-osm`, the DC slice (PJM in full, its
ring physical, the rest of the Eastern Interconnection reduced to equivalents), and `pjm-ac-osm`, PJM's physical
branches only (the other areas cut at their ties with the core's DC flows fixed there), on which an AC power flow does
not converge yet.

Both are approximate public reconstructions from OpenStreetMap: the lines and the plants are OpenStreetMap's, the load
is a placeholder, and EIA and Census data only assign substations to areas and check the ties. They are built by
`chatlmp_markets` and read from `<CHATLMP_DATA>/markets/pjm/` by the shared release-case provider
(`chatlmp_markets.release.cases`), which also words the notice, its verification line and the reason a case is not
available. The data release is published (2026.12.01): `chatlmp markets fetch pjm` downloads the pinned asset, checks
its sha256 and unpacks both cases, whose notices then carry the packed verification's label; that reason says to
fetch while the asset's pin is filled in (`release.cases.released`), and that the release is not published where it is
not. A local `chatlmp markets build pjm` is the alternative, and needs an OpenStreetMap power GeoPackage that this
repository cannot yet make from public OpenStreetMap data. Nothing here holds or reads PJM's own network model or any
PJM file: the cases carry no PJM data.
"""
from __future__ import annotations

from pathlib import Path

from chatlmp_markets.release import cases as _release

ASSET = "pjm"
DOCS = "docs/markets/pjm.md"
TERMS = ("Topology and generating plants (c) OpenStreetMap contributors (ODbL 1.0; the built network is offered under "
         "the ODbL); the load is a placeholder, not PJM's; EIA-860, EIA-861 and EIA-930 data and the Census county "
         "gazetteer (public domain) only assign substations to areas and check the ties. Typical parameters by voltage "
         "class; not PJM's network model.")

_PLACEHOLDER = ("Its plants are OpenStreetMap's and its load is a placeholder share of plant capacity, so a solve shows "
                "heavy overloads that say nothing about PJM's own flows.")

CASES = _release.market_cases(
    ASSET, terms=TERMS, docs=DOCS,
    dc=("PJM · public reconstruction (OpenStreetMap), DC slice",
        "PJM's transmission network reconstructed from OpenStreetMap with typical parameters by voltage class, the rest "
        f"of the Eastern Interconnection as equivalents. {_PLACEHOLDER} Approximate; not PJM's model."),
    ac=("PJM · public reconstruction (OpenStreetMap), physical branches only; AC does not converge yet",
        "PJM's physical branches only, typical R, X, B and ratings by voltage class; the other areas cut at their ties "
        f"with the core's DC flows fixed there. An AC power flow does not converge on it yet. {_PLACEHOLDER} "
        "Approximate; not PJM's model."))


def verification_line(folder: Path | str | None = None) -> str:
    """PJM's verification line, as the shared reader words it (`chatlmp_markets.verify.reader`): the user's own
    `chatlmp markets verify --market pjm` result, else a `verification.json` in the asset's folder (`<data>/markets/pjm`,
    passed as `folder`), with what its label means; "not measured" when there is neither."""
    return _release.verification_line(ASSET, folder)


def built() -> dict:
    """`Plugin.built` entries: each case is built when its release files are unpacked here."""
    return _release.built(CASES)


__all__ = ["ASSET", "CASES", "DOCS", "TERMS", "built", "verification_line"]
