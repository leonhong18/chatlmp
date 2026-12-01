"""A market's public network cases from the release, as the core's case providers (`chatlmp.cases.CaseProvider`).

A market package declares its two cases with `market_cases`: `<name>-osm`, the DC slice (the market in full, its ring
physical, the rest of the interconnection reduced to equivalents), and `<name>-ac-osm` (physical branches only, the
other areas cut at their ties with the core's flows fixed there; the titles a package gives say whether AC converges
on it). Each is a `ReleaseCase`: its folder is the unpacked asset's (`case_dir`), filled by `chatlmp markets fetch
<asset>` when the package pins a release of the asset, or by a local `chatlmp markets build <asset>`; with no folder it
is not available, and the reason says which of those applies (`released`), the asset's own build command and the
market's docs page. Its `notice` is the release's notice for the asset plus the market's one verification line (`verification_line`:
the shared reader `chatlmp_markets.verify.reader`, which reads the user's own `markets verify` result, then the
`verification.json` the packer puts at the asset's top, `<data>/markets/<asset>/verification.json`, and words the
label with what it means), declared so the case lists show it without loading the case. A loaded case carries that
notice, the terms (`meta["terms"]`: the terms the packer wrote into its `case.json`, the OpenStreetMap credit with the
licence's address, the extract's date and the share-alike offer, followed by the market's own text, `with_terms`) and,
when the case has no costs, fuel-based studio costs. `built(cases)` gives the `Plugin.built` entries.

Standard library and the release's `layout` at import, as `layout.py`: the case reader and the core's cost model load
only when a case does.
"""
from __future__ import annotations

from pathlib import Path

from . import layout

CASE_FILES = ("case.npz", "case.json")
VERIFICATION = layout.VERIFICATION


def verification_line(market: str, folder: Path | str | None = None) -> str:
    """The market's verification line, as every market's notice words it (`chatlmp_markets.verify.reader`): the user's
    own `markets verify` result, else the `verification.json` in `folder`, the unpacked asset's folder where the packer
    puts it (`asset_folder`); "not measured" when there is neither (an unreadable file counts as none)."""
    from ..verify.reader import verification_line as line

    return line(market, folder)


def asset_folder(asset: str) -> Path:
    """The unpacked asset's folder, `<data>/markets/<asset>`, which holds its packed `verification.json` (it may not
    exist)."""
    return layout.asset_dir(asset)


def with_terms(packed, market_terms: str) -> str:
    """A loaded case's `meta["terms"]`: the terms the packer wrote into its `case.json` (the OpenStreetMap credit, the
    licence's address, the extract's date and the share-alike offer), followed by the market's own text; the market's
    text alone when the case carries none."""
    packed = packed.strip() if isinstance(packed, str) else ""
    if not packed or market_terms in packed:
        return packed or market_terms
    return f"{packed} {market_terms}"


AC_CAVEAT = "AC power flow does not converge on this case yet (its physical branches only), as its title says"


def with_ac_caveat(caveats, title: str, description: str) -> list:
    """A loaded case's `meta["caveats"]`, plus `AC_CAVEAT` when its provider's title or description says AC does not
    converge on it: an AC failure's advice quotes the caveats that name AC, so it says the case is documented so."""
    out = [c for c in caveats or [] if isinstance(c, str)] if isinstance(caveats, (list, tuple)) else []
    said = "AC does not converge" in title or "does not converge" in description
    return out + [AC_CAVEAT] if said and AC_CAVEAT not in out else out


def released(asset: str) -> bool:
    """Whether the asset's pin carries a sha256: the release is published and `markets fetch` can check it."""
    try:
        return bool((layout.pins().get(asset) or {}).get("sha256"))
    except Exception:  # noqa: BLE001 - an unreadable pin table is not a release
        return False


class ReleaseCase:
    """One case of a market's release asset (`chatlmp.cases.CaseProvider`; module docstring).

    `asset` is the release asset that holds it (`pjm`); `market` the name the reasons use (default: the release's own
    display name); `docs` the market's docs page (default `docs/markets/<asset>.md`); `terms` the sources' terms a
    loaded case carries; `fetch_note`, when given, is said in parentheses after the fetch command (MISO's "nothing is
    downloaded from MISO")."""

    reconstructed = True

    def __init__(self, case_id: str, title: str, description: str, *, asset: str, terms: str,
                 market: str | None = None, docs: str | None = None, fetch_note: str | None = None):
        self.id, self.title, self.description = case_id, title, description
        self.asset, self.terms = asset, terms
        self.market = market or layout.DISPLAY.get(asset, asset)
        self.docs = docs or f"docs/markets/{asset}.md"
        self.fetch_note = fetch_note

    def __repr__(self) -> str:
        return f"{type(self).__name__}({self.id!r}, asset={self.asset!r})"

    def folder(self) -> Path | None:
        """The case's folder in the unpacked asset, or None when no fetched or built asset holds it."""
        return layout.case_dir(self.id)

    @property
    def notice(self) -> str:
        """The release's notice for the asset and the market's verification line, read from the user's own run or the
        asset's folder (declared, so the case lists show it unloaded; the core sets it as a loaded case's
        `meta["notice"]`)."""
        return f"{layout.notice(self.asset)} {verification_line(self.asset, asset_folder(self.asset))}"

    def fix(self) -> str:
        """How to get the case: fetch it when the asset's pin is filled (else, that the release is not published), and
        what a local build needs (the asset's own build command); the docs page."""
        note = f" ({self.fetch_note})" if self.fetch_note else ""
        fetch = f"`{layout.command('markets fetch')} {self.asset}`"
        build = (f"a local `{layout.build_command(self.asset)}` needs a power GeoPackage this repository cannot yet "
                 f"make from public OpenStreetMap data alone")
        if released(self.asset):
            return f"run {fetch}{note}; or {build} ({self.docs})"
        return (f"the network data release is not published yet, so {fetch} refuses until its pin is filled in{note}; "
                f"{build} ({self.docs})")

    def _check(self, d: Path | None) -> tuple[bool, str]:
        if d is None:
            where = f"no {self.market} network release is unpacked in the data directory ({layout.data_root()})"
        else:
            missing = [f for f in CASE_FILES if not (d / f).is_file()]
            if not missing:
                return True, ""
            where = f"{d} has no {' or '.join(missing)}"
        return False, f"{where}: {self.fix()}"

    def available(self) -> tuple[bool, str]:
        return self._check(self.folder())

    def sources(self) -> list[Path]:
        """The files the case is read from, and the verification files its notice reads when they exist."""
        from ..verify.reader import verification_path

        d = self.folder()
        if d is None:
            return []
        extra = [p for p in (verification_path(self.asset), asset_folder(self.asset) / VERIFICATION) if p.is_file()]
        return [d / f for f in CASE_FILES] + extra

    def load(self):
        from chatlmp.model.costs import studio_gencost

        from ..verify.caseio import read_case

        d = self.folder()
        ok, why = self._check(d)
        if not ok:  # what the core's `load_case` raises for a case whose files are missing
            raise FileNotFoundError(f"case {self.id!r} unavailable: {why}")
        case = read_case(d)
        case.id = self.id
        case.meta["notice"] = self.notice
        case.meta["terms"] = with_terms(case.meta.get("terms"), self.terms)
        case.meta["caveats"] = with_ac_caveat(case.meta.get("caveats"), self.title, self.description)
        case.meta["source"] = f"{self.asset} network release: {d.name}"
        if case.gencost is None:  # the release carries no costs: fuel-based studio costs, as the core's cases use
            case.meta.setdefault("cost_models", {})["studio"] = studio_gencost(case)
            case.gencost = case.meta["cost_models"]["studio"]
            case.meta["costs"] = "studio"
        return case


def market_cases(asset: str, *, dc: tuple[str, str], ac: tuple[str, str], terms: str, name: str | None = None,
                 market: str | None = None, docs: str | None = None,
                 fetch_note: str | None = None) -> tuple[ReleaseCase, ReleaseCase]:
    """A market's two cases in `asset`: `<name>-osm` (the DC slice) and `<name>-ac-osm` (physical branches only),
    each from its `(title, description)`. `name` defaults to the asset (SPP's western slice: `name="spp-west"`); the other
    keywords are `ReleaseCase`'s."""
    stem = name or asset
    kw = dict(asset=asset, terms=terms, market=market, docs=docs, fetch_note=fetch_note)
    return (ReleaseCase(f"{stem}-osm", *dc, **kw), ReleaseCase(f"{stem}-ac-osm", *ac, **kw))


def built(cases) -> dict:
    """`Plugin.built` entries: each case is built when its release files are unpacked here."""
    return {c.id: (lambda c=c: c.available()[0]) for c in cases}


__all__ = ["CASE_FILES", "ReleaseCase", "VERIFICATION", "asset_folder", "built", "market_cases", "released",
           "verification_line", "with_terms"]
