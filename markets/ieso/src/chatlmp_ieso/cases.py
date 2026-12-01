"""IESO's network cases from the markets data release: `ieso-osm` and `ieso-ac-osm`.

Both are public reconstructions of the Ontario transmission network from OpenStreetMap, with OpenStreetMap's plants as
generators and a placeholder load sized to the whole interconnection (docs/markets/data.md). Neither is the IESO's
model, no IESO file feeds them, and EIA and Census data serve only for area footprints on the US side (EIA's data
stop at the border). They live in the unpacked asset
`ieso` under `$CHATLMP_DATA/markets/ieso/`. The data release is published (2026.12.01): `chatlmp markets fetch ieso`
downloads the pinned asset, checks its sha256 and unpacks it; `chatlmp markets build ieso ...` builds it on your
machine from public inputs instead. `fix()` offers the fetch while the asset's pin is filled in
(`chatlmp_markets.release.cases.released`), and says the release is not published where it is not.
`chatlmp_markets.release.case_dir` finds each case's folder from the asset's `asset.json`, never outside it, and
`verify.caseio.read_case` reads it.

The notice every list and result carries is the release's own for the asset (`release.notice`, as every market's:
OpenStreetMap's lines, stations and plants with a placeholder load) and quotes the shared verification line
(`chatlmp_markets.verify.reader`): the label `chatlmp markets verify --market ieso` wrote
(`$CHATLMP_DATA/markets/verification/ieso.json`), else the one packed at the asset's top, what blocks it and what the
label means and does not mean, or that it was not measured. A loaded case's terms are the ones the packer wrote into
its `case.json` (the OpenStreetMap credit with the licence's address, the extract's date and the share-alike offer)
followed by `TERMS`.
"""
from __future__ import annotations

from pathlib import Path

from chatlmp_markets import release
from chatlmp_markets.verify import reader

ASSET = "ieso"
MARKET = "ieso"
TERMS = ("Topology and plants (c) OpenStreetMap contributors (ODbL 1.0; the built network is offered under the ODbL); "
         "area footprints from public data (EIA and Census, public domain, on the US side). Load is a placeholder. "
         "Typical parameters by voltage class; not the IESO's network model.")
NOTICE = release.notice(ASSET)  # the release's notice, as every market's: OSM plants and a placeholder load


def fix() -> str:
    """How to get the cases, as the pins stand (`release.cases.released`, read when called): fetch the published asset,
    or, where its pin is not filled in, that the release is not published; the local build either way."""
    from chatlmp_markets.release.cases import released

    build = (f"build it on your machine with `{release.layout.build_command(ASSET)}` (docs/markets/data.md lists the "
             "inputs)")
    if released(ASSET):
        return f"not in place: run `chatlmp markets fetch {ASSET}` (the published data release); or {build}"
    return (f"not in place: nothing of the data release is published yet, so `chatlmp markets fetch {ASSET}` cannot "
            f"get it today; {build}")


def verification_path() -> Path:
    """Where `chatlmp markets verify --market ieso` writes its figures: the shared reader's path,
    `<data>/markets/verification/ieso.json`, outside the asset folder a fetch replaces (read when called)."""
    return reader.verification_path(MARKET)


def verification_line() -> str:
    """The shared line every market's notice quotes (`chatlmp_markets.verify.reader`): the label, what blocks it, and
    what the label means and does not mean; or that IESO was not measured. The user's own run comes first, then a
    `verification.json` packed in the asset."""
    return reader.verification_line(MARKET, release.asset_dir(ASSET))


class IesoCaseProvider:
    """One IESO network case of the data release (module docstring)."""

    reconstructed = True

    def __init__(self, case_id: str, title: str, description: str) -> None:
        self.id, self.title, self.description = case_id, title, description

    @property
    def notice(self) -> str:
        return f"{NOTICE} {verification_line()}"

    def folder(self) -> Path | None:
        return release.case_dir(self.id)

    def available(self) -> tuple[bool, str]:
        d = self.folder()
        if d is not None and (d / "case.npz").is_file() and (d / "case.json").is_file():
            return True, ""
        return False, f"{self.id}: {fix()}"

    def sources(self) -> list[Path]:
        out = [release.data_root() / ASSET / "asset.json", verification_path(),
               release.asset_dir(ASSET) / "verification.json"]
        d = self.folder()
        if d is not None:
            out += [d / "case.npz", d / "case.json"]
        return out

    def load(self):
        from chatlmp.model.costs import studio_gencost
        from chatlmp_markets.release.cases import with_ac_caveat, with_terms
        from chatlmp_markets.verify.caseio import read_case

        ok, why = self.available()
        if not ok:
            raise FileNotFoundError(why)
        case = read_case(self.folder())
        case.id, case.name = self.id, self.title
        case.meta["notice"] = self.notice
        case.meta["terms"] = with_terms(case.meta.get("terms"), TERMS)
        case.meta["caveats"] = with_ac_caveat(case.meta.get("caveats"), self.title, self.description)
        info = release.asset_info(ASSET) or {}
        case.meta["asset"] = {k: info[k] for k in ("release", "osm_extract") if k in info}
        if case.gencost is None:  # fuel-based studio costs, as the core's public cases get them
            case.meta["cost_models"] = {"studio": studio_gencost(case)}
            case.gencost = case.meta["cost_models"]["studio"]
            case.meta["costs"] = "studio"
        return case


PROVIDERS = (
    IesoCaseProvider(
        "ieso-osm", "IESO · Ontario, DC (public reconstruction, OpenStreetMap)",
        "Ontario's transmission network reconstructed from OpenStreetMap, kept in full with a physical ring of its "
        "neighbours and the rest of the interconnection reduced to DC equivalents, for DC studies. Generators are "
        "OpenStreetMap's plants and the load a placeholder sized to the whole interconnection, so DC flows show heavy "
        "overloads that say nothing about Ontario's grid. Approximate; not IESO's model."),
    IesoCaseProvider(
        "ieso-ac-osm", "IESO · Ontario, physical branches only (public reconstruction, OpenStreetMap; AC does not "
        "converge yet)",
        "Ontario's transmission network reconstructed from OpenStreetMap with physical branches only, the rest of the "
        "interconnection cut at its ties with the core's flows fixed as injections. An AC solve does not converge on it "
        "yet. Generators are OpenStreetMap's plants and the load a placeholder. Approximate; not IESO's model."),
)


def network_built() -> bool:
    return any(p.available()[0] for p in PROVIDERS)


__all__ = ["ASSET", "NOTICE", "PROVIDERS", "TERMS", "IesoCaseProvider", "fix", "network_built", "verification_line"]
