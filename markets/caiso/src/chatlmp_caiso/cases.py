"""CAISO's network cases from the data release (docs/markets/data.md): `caiso-osm` and `caiso-ac-osm`, public
reconstructions of the network around the CAISO balancing area from OpenStreetMap, with OpenStreetMap's plants as
generators and a placeholder load.

- `caiso-osm`, for DC studies: the market's network in full, a physical ring of its neighbours, the rest of the
  Western Interconnection reduced to DC equivalents.
- `caiso-ac-osm`: the market's network with physical branches only, the rest cut at its ties, the core's flows on them
  fixed as injections. AC power flow does not converge on it yet, so its title says so.

Neither is CAISO's model, and neither holds CAISO data: the network and its plants are OpenStreetMap's (ODbL), the
market footprints come from EIA-861 service territories on Census counties, and EIA-860 plants serve only as area
evidence (public domain). No EIA-860 generator and no EIA-930 load is placed on them (only the ERCOT case places those);
the load is a placeholder, not CAISO's demand.

**Where the files come from.** The release asset `caiso`, unpacked under `$CHATLMP_DATA/markets/caiso`. The release
is published (2026.12.01): `chatlmp markets fetch caiso` downloads the pinned asset, checks its sha256 and unpacks it.
`available()` offers that fetch while the asset's pin is filled in (`chatlmp_markets.release.cases.released`), and
says the release is not published where it is not. The local path is `chatlmp markets build caiso ...`
(docs/markets/data.md has its inputs). `chatlmp_markets.release.case_dir` finds each case's folder by the asset's `asset.json`, never outside it. A
loaded case's terms are the ones the packer wrote into its `case.json` (the OpenStreetMap credit with the licence's
address, the extract's date and the share-alike offer) followed by `TERMS`.

Each case carries its notice (`meta["notice"]`, and the provider's own `notice`, so the case lists show it without
loading): the shared disclaimer (`release.notice`) and the shared verification line (`chatlmp_markets.verify.reader`,
one reader and one line for every market): the label of the document `chatlmp markets verify --market caiso` writes
(`<data>/markets/verification/caiso.json`, outside every asset), else of one packed in the asset, with what blocks it
and what the label means and does not mean; "not measured" until one exists. The verifier measures CAISO on the West
network (`west-osm`) and judges the CISO balancing area, so both cases quote the market's one line. Standard library
only at import: the plug-in module stays cheap.
"""
from __future__ import annotations

from pathlib import Path

ASSET = "caiso"
MARKET = "CAISO"
TERMS = ("Topology and plants (c) OpenStreetMap contributors (ODbL 1.0; the built network is offered under the ODbL); "
         "market footprints from EIA-861 service territories on Census counties, and EIA-860 plants as area evidence "
         "(public domain). No EIA-860 generator or EIA-930 load is placed on the case: its generators are "
         "OpenStreetMap's plants and its load is a placeholder, not CAISO's demand. Typical parameters by voltage class; "
         "not CAISO's network model.")
AC_NOTE = "physical branches only; AC does not converge yet"
KINDS = {
    "caiso-osm": ("DC", "the transmission network around the CAISO balancing area in full, with a physical ring of its "
                        "neighbours and the rest of the Western Interconnection reduced to DC equivalents: for DC "
                        "studies (DC power flow, DC-OPF, N-1 screens)"),
    "caiso-ac-osm": (AC_NOTE, "the transmission network around the CAISO balancing area with physical branches only, "
                              "the rest of the West cut at its ties and the core's flows on them fixed as injections. "
                              "AC power flow does not converge on it yet"),
}


def _release():
    from chatlmp_markets.release import layout

    return layout


def verification_files() -> list[Path]:
    """Where the shared reader looks for CAISO's verification, first found first: the user's own run, then one packed
    in the asset."""
    from chatlmp_markets.verify import reader

    return [reader.verification_path(ASSET), _release().data_root() / ASSET / "verification.json"]


def verification_line() -> str:
    """The shared line (`reader.verification_line`): the label, what blocks it and what the label means and does not
    mean, or "Verification: not measured."."""
    from chatlmp_markets.verify import reader

    return reader.verification_line(ASSET, _release().data_root() / ASSET)


class CaisoCaseProvider:
    """One of CAISO's two network cases (module docstring)."""

    reconstructed = True

    def __init__(self, case_id: str):
        if case_id not in KINDS:
            raise ValueError(f"no CAISO case {case_id!r}: one of {', '.join(KINDS)}")
        kind, what = KINDS[case_id]
        self.id = case_id
        self.title = f"{MARKET} · {kind} (public reconstruction, OpenStreetMap)"
        self.description = (f"A reconstruction of {what}, from OpenStreetMap (typical parameters by voltage class), with "
                            f"OpenStreetMap's plants as its generators and a placeholder load, so a DC power flow can "
                            f"overload many branches. Approximate; not {MARKET}'s model.")

    @property
    def notice(self) -> str:
        return f"{_release().notice(ASSET)} {verification_line()}"

    def folder(self) -> Path | None:
        """The case's folder in an unpacked asset (`release.case_dir`), when it holds both files."""
        d = _release().case_dir(self.id)
        return d if d is not None and (d / "case.npz").is_file() and (d / "case.json").is_file() else None

    def available(self) -> tuple[bool, str]:
        if self.folder() is not None:
            return True, ""
        from chatlmp_markets.release.cases import released

        rel = _release()
        build = rel.build_command(ASSET)  # the West build's own arguments
        fetch = rel.command(f"markets fetch {ASSET}")
        if released(ASSET):
            return False, (f"not in place: run `{fetch}` (the published data release); or build it locally with "
                           f"`{build}` (docs/markets/data.md has the inputs)")
        return False, (f"not in place: the data release is not published yet, so `{fetch}` refuses until a commit pins "
                       f"it; build it locally with `{build}` (docs/markets/data.md has the inputs)")

    def sources(self) -> list[Path]:
        """What a long-lived process stats: the asset's `asset.json`, the case's files and both places its verification
        is read from (paths may not exist yet)."""
        rel = _release()
        out = [rel.data_root() / ASSET / "asset.json", *verification_files()]
        d = rel.case_dir(self.id)
        if d is not None:
            out += [d / "case.npz", d / "case.json"]
        return out

    def load(self):
        d = self.folder()
        if d is None:
            raise FileNotFoundError(f"{self.id} is {self.available()[1]}")
        from chatlmp.model.costs import studio_gencost
        from chatlmp_markets.release.cases import with_ac_caveat, with_terms
        from chatlmp_markets.verify.caseio import read_case

        case = read_case(d)
        case.id, case.name = self.id, self.title
        case.meta["notice"] = self.notice
        case.meta["terms"] = with_terms(case.meta.get("terms"), TERMS)
        case.meta["caveats"] = with_ac_caveat(case.meta.get("caveats"), self.title, self.description)
        info = _release().asset_info(ASSET) or {}
        case.meta["asset"] = {k: info[k] for k in ("release", "osm_extract") if k in info}
        if case.gencost is None:  # fuel-based studio costs, as the core's reconstructed cases have
            if len(case.gen_fuel) < case.ng:
                case.gen_fuel = [*case.gen_fuel, *["unknown"] * (case.ng - len(case.gen_fuel))]
            case.meta["cost_models"] = {"studio": studio_gencost(case)}
            case.gencost = case.meta["cost_models"]["studio"]
            case.meta["costs"] = "studio"
        return case


PROVIDERS: tuple[CaisoCaseProvider, ...] = tuple(CaisoCaseProvider(cid) for cid in KINDS)

__all__ = ["AC_NOTE", "ASSET", "CaisoCaseProvider", "KINDS", "PROVIDERS", "TERMS", "verification_files",
           "verification_line"]
