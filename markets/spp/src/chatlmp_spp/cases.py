"""SPP's network cases from the market data release (`chatlmp_markets.release`): public reconstructions from
OpenStreetMap (EIA-861 and Census for the footprint), never SPP's own model.

| Case | What it is |
|---|---|
| `spp-osm` | SPP East (SWPP) in full, a physical ring of its neighbours, the rest of the Eastern Interconnection reduced to DC equivalents: for DC studies |
| `spp-ac-osm` | SPP East with physical branches only, cut at its ties with the core's flows fixed as injections; AC does not converge on it yet |
| `spp-west-osm` | SPP West (SWPW), the same way on the Western Interconnection: for DC studies |
| `spp-west-ac-osm` | SPP West, physical branches only, ties fixed; AC does not converge on it yet |

All four sit in the release asset `spp` (`release.LAYOUT`). The release is published (2026.12.01): a case is available
once `chatlmp markets fetch spp` has installed the asset, or `chatlmp markets build spp ...` has built it locally
(docs/markets/data.md). `available()` offers the fetch while the asset's pin is filled in
(`chatlmp_markets.release.cases.released`), and says the release is not published where it is not. Each carries the shared
notice (`release.notice`, every surface shows it) and the shared verification line (`chatlmp_markets.verify.reader`:
the user's own `markets verify --market spp` result, else the one packed at the asset's top; its label, what blocks
it, and what the label means and does not mean), "not measured" until there is one. `markets verify --market spp`
judges SPP's Eastern footprint (EIA-930's SWPP) only, so the West cases say no label applies to them rather than quote
the East's. A loaded case's terms are the ones the packer wrote into its `case.json` (the OpenStreetMap credit with the
licence's address, the extract's date and the share-alike offer) followed by `TERMS`.
"""
from __future__ import annotations

from pathlib import Path

from chatlmp_markets.release.layout import notice as _shared_notice
from chatlmp_markets.verify.schema import meaning as _meaning

ASSET = "spp"
MARKET = "SPP"
TERMS = ("Topology and plants (c) OpenStreetMap contributors (ODbL 1.0; the built network is offered under the ODbL); "
         "market footprints from EIA-861 service territories on Census counties, and EIA-860 plants as area evidence "
         "(public domain). No EIA generator, load or interchange data is placed: the load is a placeholder sized to the "
         "whole interconnection. Typical parameters by voltage class; not SPP's network model.")
NOTICE = _shared_notice(ASSET)
# Beside every printed label (the shared verifier's own sentence; docs/markets/spp.md says the same).
MATCHED_MEANS = _meaning(MARKET)
AC_GAP = "AC does not converge on it yet"
WEST_NOT_MEASURED = ("Verification: not measured for SPP West, and no label applies to it: `markets verify --market "
                     "spp` judges SPP's Eastern footprint (EIA-930's SWPP) only; any figure of the West build its file "
                     "reports beside the East's is not judged.")


def verification_line(side: str = "East") -> str:
    """The shared verification line for SPP (`chatlmp_markets.verify.reader.verification_line`): the label, what blocks
    it and what the label means and does not mean, or "Verification: not measured.". The West cases get
    `WEST_NOT_MEASURED`: the verifier never judges SPP's western footprint (a West figure its file may report beside
    the East's is not judged), so the East's label would misdescribe them."""
    if side != "East":
        return WEST_NOT_MEASURED
    from chatlmp_markets.release import layout
    from chatlmp_markets.verify.reader import verification_line as shared

    return shared("spp", layout.data_root() / ASSET)


class SppNetworkProvider:
    """One SPP network case of the release (module docstring)."""

    reconstructed = True

    def __init__(self, case_id: str, title: str, description: str, side: str = "East") -> None:
        self.id, self.title, self.description, self.side = case_id, title, description, side

    @property
    def notice(self) -> str:
        return f"{NOTICE} {verification_line(self.side)}"

    def _dir(self) -> Path | None:
        from chatlmp_markets.release import layout

        return layout.case_dir(self.id)

    def available(self) -> tuple[bool, str]:
        d = self._dir()
        if d is not None and (d / "case.npz").is_file() and (d / "case.json").is_file():
            return True, ""
        from chatlmp_markets.release.cases import released
        from chatlmp_markets.release.layout import command

        build = command(f"markets build {ASSET} --source <OpenStreetMap power GeoPackage> --inputs east=<east inputs.yaml> "
                        "--inputs west=<west inputs.yaml>")
        fetch = command(f"markets fetch {ASSET}")
        how = (f"run `{fetch}` (the published data release); or build it locally with" if released(ASSET) else
               f"the data release is not uploaded yet, so `{fetch}` refuses until a commit pins it; build it locally "
               "with")
        return False, (f"{self.id} is not in place: {how} `{build}` (both builds; docs/markets/data.md names the inputs, "
                       "and the GeoPackage's columns a public OpenStreetMap extract alone does not give)")

    def sources(self) -> list[Path]:
        from chatlmp_markets.release import layout
        from chatlmp_markets.verify.reader import verification_path

        out = [layout.data_root() / ASSET / "asset.json", layout.data_root() / ASSET / "verification.json",
               verification_path("spp")]
        d = self._dir()
        if d is not None:
            out += [d / "case.npz", d / "case.json"]
        return out

    def load(self):
        from chatlmp.model.costs import studio_gencost
        from chatlmp_markets.release import layout
        from chatlmp_markets.release.cases import with_ac_caveat, with_terms
        from chatlmp_markets.verify.caseio import read_case

        ok, why = self.available()
        if not ok:
            raise FileNotFoundError(why)
        case = read_case(self._dir())
        case.id, case.name = self.id, self.title
        case.meta["notice"] = self.notice
        case.meta["terms"] = with_terms(case.meta.get("terms"), TERMS)
        case.meta["caveats"] = with_ac_caveat(case.meta.get("caveats"), self.title, self.description)
        info = layout.asset_info(ASSET) or {}
        case.meta["asset"] = {"name": ASSET, **{k: info[k] for k in ("release", "osm_extract") if k in info}}
        if case.gencost is None or len(case.gencost) != len(case.gen):
            case.meta["cost_models"] = {"studio": studio_gencost(case)}
            case.gencost = case.meta["cost_models"]["studio"]
            case.meta["costs"] = "studio"
        return case


def _provider(case_id: str, side: str, ac: bool) -> SppNetworkProvider:
    area = "East (SWPP)" if side == "East" else "West (SWPW)"
    ic = "Eastern" if side == "East" else "Western"
    if ac:
        title = f"SPP · {side}, physical branches only; {AC_GAP} (public reconstruction, OSM)"
        what = (f"SPP {area} with physical branches only, cut at its ties with the {ic} Interconnection's flows fixed as "
                f"injections; {AC_GAP}.")
    else:
        title = f"SPP · {side}, DC (public reconstruction, OSM)"
        what = (f"SPP {area} in full, with a physical ring of its neighbours and the rest of the {ic} Interconnection "
                "reduced to DC equivalents: for DC studies.")
    return SppNetworkProvider(case_id, title, f"{what} Rebuilt from OpenStreetMap (typical parameters by voltage class), "
                                              "OpenStreetMap's plants as its generators and a placeholder load sized to "
                                              "the whole interconnection, so a DC flow shows many overloaded branches. "
                                              f"Approximate; not {MARKET}'s model.", side)


PROVIDERS: tuple[SppNetworkProvider, ...] = (
    _provider("spp-osm", "East", ac=False),
    _provider("spp-ac-osm", "East", ac=True),
    _provider("spp-west-osm", "West", ac=False),
    _provider("spp-west-ac-osm", "West", ac=True),
)
CASE_IDS = tuple(p.id for p in PROVIDERS)


def any_available() -> bool:
    return any(p.available()[0] for p in PROVIDERS)


__all__ = ["AC_GAP", "ASSET", "CASE_IDS", "MATCHED_MEANS", "NOTICE", "PROVIDERS", "SppNetworkProvider", "TERMS",
           "WEST_NOT_MEASURED", "any_available", "verification_line"]
