"""The public ERCOT case `ercot-osm`, loaded from whichever was written last of an installed release asset's case folder
(`chatlmp markets fetch ercot` or `chatlmp markets build ercot`) and this package's own build (`paths.OUT`, `python -m
chatlmp_market_ercot build`): the build or fetch you ran last is the case you open (`default_dir`).

Its notice is the release's notice for ERCOT, that every shunt in it is synthetic, and one verification line: the label
of a verification of this very case (its fingerprint), read from the user's own `verify` result
(`<data>/markets/verification/ercot.json`, outside every asset) or else from a `verification.json` packed in the
installed asset (`verification_line`)."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

import numpy as np

from chatlmp.model.case import PMIN, Case
from chatlmp.model.costs import studio_gencost

from . import paths

CASE_ID = "ercot-osm"
TERMS = ("Topology (c) OpenStreetMap contributors (ODbL 1.0; the built network is offered under the ODbL); generators "
         "EIA-860, load EIA-930 by EIA-861 sales, footprint EIA-861 on Census Gazetteer points and the Census Texas "
         "outline (public domain); series-capacitor sites from ERCOT's PGRR120 and NPRR1280 revision requests. "
         "Impedances typical by voltage class; not ERCOT's network model.")
POPULATION_CREDIT = "County loads weighted by U.S. Census Bureau county population estimates, Vintage 2024 (public domain)."
FORM1_CREDIT = ("Line ratings by owner from FERC Form 1 transmission-line statistics via Catalyst Cooperative's PUDL, "
                "CC-BY-4.0 (https://creativecommons.org/licenses/by/4.0/); typical by voltage class elsewhere.")
SHUNTS_NOTE = ("Every shunt in the case is synthetic, added by a stated rule so that the AC power flow solves; none is "
               "real equipment.")
ASSET_ATTRIBUTION = "the asset's ATTRIBUTION.md"  # the release notice's pointer to the sources (`release.notice`)
OWN_ATTRIBUTION = "ATTRIBUTION.txt beside the case"  # where a build of this package lists them


def terms(report: dict) -> str:
    """The case's terms: `TERMS`, plus the credits of the optional inputs its build used (from its build report)."""
    parts = [TERMS]
    if (report.get("inputs") or {}).get("population"):
        parts.append(POPULATION_CREDIT)
    if (report.get("line_ratings") or {}).get("ratings"):
        parts.append(FORM1_CREDIT)
    return " ".join(parts)


def _notice() -> str:
    """The markets' one disclaimer for ERCOT (`chatlmp_markets.release.notice`), the wording every market case uses."""
    try:
        from chatlmp_markets.release import notice
    except ImportError:  # the shared layer is a dependency; this is its text should it ever be absent
        return ("Approximate public reconstruction of the ERCOT transmission network (OpenStreetMap ODbL, EIA). Not "
                "ERCOT's model and not endorsed by ERCOT; not for operational, planning, investment or trading "
                "decisions.")
    return notice("ercot")


NOTICE = _notice()
MATCHED_MEANS = ("Matched means the case is consistent with the public data it was built from (OpenStreetMap's lines, "
                 "EIA's generators, EIA-930's load and interchange); it does not mean its topology, impedances, "
                 "ratings, flows or prices match ERCOT's.")


def verification_file(local: bool = False) -> Path:
    """Where `verify` writes ERCOT's document: `<data>/markets/verification/ercot.json` (`ercot-local.json` once it holds
    a price comparison, which no notice reads), where the shared verifier writes every market's
    (`chatlmp_markets.verify.reader.verification_path`), outside every release asset."""
    try:
        from chatlmp_markets.verify.reader import verification_path
    except ImportError:  # the shared layer is a dependency; this is its layout should it ever be absent
        from chatlmp import config

        return Path(config.DATA) / "markets" / "verification" / ("ercot-local.json" if local else "ercot.json")
    return verification_path("ercot", local)


def asset_root(directory: Path) -> Path | None:
    """The installed release asset a case folder belongs to (`<data>/markets/ercot`, two levels up, holding
    `asset.json`), or None for a folder outside every asset (this package's own build, or a build folder)."""
    root = Path(directory).parent.parent
    return root if (root / "asset.json").is_file() else None


def _stamp(directory: Path) -> tuple:
    out = []
    for f in ("case.npz", "case.json"):
        st = (directory / f).stat()
        out.append((st.st_size, st.st_mtime_ns))
    return tuple(out)


@lru_cache(maxsize=8)
def _fingerprint(folder: str, stamp: tuple) -> str | None:  # noqa: ARG001: `stamp` keys the cache to the files' state
    """The case's content fingerprint (`chatlmp_markets.verify.caseio.fingerprint`, what a verification document records
    under `case.fingerprint`), or None when it cannot be computed."""
    try:
        from chatlmp_markets.verify.caseio import fingerprint
    except ImportError:
        return None
    try:
        return fingerprint(folder)
    except (OSError, ValueError):
        return None


def _documents(directory: Path) -> list[dict]:
    """ERCOT's verification documents that may describe the case: the user's own `verify` result, then the one packed
    in the installed asset the case belongs to. An unreadable file counts as absent."""
    root = asset_root(directory)
    out = []
    for p in (verification_file(), root / "verification.json" if root is not None else None):
        if p is None or not p.is_file():
            continue
        try:
            doc = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(doc, dict) and doc.get("market") in (None, "ercot"):
            out.append(doc)
    return out


def verification_line(directory: Path) -> str:
    """One line from the verification of the case in `directory` (the first of `_documents` whose `case.fingerprint` is
    this case's), or that it was not measured; beside the label, what the label means. A verification of another build
    of `ercot-osm` (another hour, another extract) is never quoted for this one."""
    directory = Path(directory)
    if not ((directory / "case.npz").is_file() and (directory / "case.json").is_file()):
        return "Verification: not measured."
    docs = _documents(directory)
    if not docs:
        return "Verification: not measured."
    fp = _fingerprint(str(directory), _stamp(directory))
    v = next((d for d in docs if fp is None or (d.get("case") or {}).get("fingerprint") == fp), None)
    if v is None:
        return ("Verification: not measured for this build (the ERCOT verification on this machine describes another "
                "build of the case; `python -m chatlmp_market_ercot verify` measures this one).")
    lab = v.get("labels") or {}
    head = f"{lab.get('label', '?')}" + (f" (not verified: {', '.join(lab['blocking'])})" if lab.get("blocking") else "")
    return f"Verification: {head}. {MATCHED_MEANS} {v.get('summary', 'See verification.json')}."


def notice_for(directory: Path) -> str:
    """The notice of the case in `directory`: the release's notice for ERCOT (its sources pointer made true for a
    build outside an asset, which lists them in its own ATTRIBUTION.txt), that every shunt is synthetic, and the
    verification line."""
    text = NOTICE
    root = asset_root(directory)
    if root is None or not (root / "ATTRIBUTION.md").is_file():
        text = (text.replace(ASSET_ATTRIBUTION, OWN_ATTRIBUTION) if ASSET_ATTRIBUTION in text
                else f"{text} Its sources are listed in {OWN_ATTRIBUTION}.")
    return f"{text} {SHUNTS_NOTE} {verification_line(directory)}"


def asset_case_dir() -> Path | None:
    """The case folder of an installed release asset (fetched, or built by `chatlmp markets build ercot`), or None."""
    try:
        from chatlmp_markets.release import case_dir
    except ImportError:
        return None
    return case_dir(CASE_ID)


def written_at(directory: Path | None) -> int | None:
    """When the case in `directory` was written (its `case.json`: a build's completion marker, a fetch's unpack time),
    or None when it holds no complete case."""
    if directory is None:
        return None
    try:
        if not (directory / "case.npz").is_file():
            return None
        return (directory / "case.json").stat().st_mtime_ns
    except OSError:
        return None


def _how_to_get() -> str:
    """How to get the case, as the pins stand: fetch the data release's `ercot` asset while its pin is filled in
    (`chatlmp_markets.release.cases.released`; the release 2026.12.01 pins it), or build it."""
    build = "`python -m chatlmp_market_ercot inputs` lists what the build needs (docs/markets/ercot.md)"
    try:
        from chatlmp_markets.release.cases import released
        from chatlmp_markets.release.layout import command
    except ImportError:  # no shared markets layer: no release to fetch from
        return f"build it: {build}"
    if released("ercot"):
        return f"run `{command('markets fetch ercot')}` (the published data release), or build it: {build}"
    return f"no ERCOT asset is published yet, so build it: {build}"


def default_dir() -> Path:
    """The folder `ercot-osm` opens: of an installed release asset's case folder and this package's own build
    (`paths.OUT`), the one written last; either alone when only one holds a case; this package's folder when neither
    does (`available()` then says how to build it)."""
    asset, own = asset_case_dir(), paths.OUT
    a, o = written_at(asset), written_at(own)
    if a is None:
        return own
    if o is None:
        return asset
    return asset if a >= o else own


class ErcotPublicProvider:
    id = CASE_ID
    title = "ERCOT · public reconstruction (OSM, EIA)"
    reconstructed = True
    description = ("ERCOT's transmission network reconstructed from OpenStreetMap (345/138/69 kV; impedances typical, "
                   "line ratings from the owner's FERC Form 1 where it files one), generators from EIA-860, one hour's "
                   "load from EIA-930. Approximate; not ERCOT's model.")

    def __init__(self, directory: Path | None = None) -> None:
        self._dir = Path(directory) if directory is not None else None

    @property
    def dir(self) -> Path:
        """The case folder: the one given, else `default_dir()` as it is now (a later build or fetch is seen)."""
        return self._dir if self._dir is not None else default_dir()

    @property
    def notice(self) -> str:
        """The disclaimer, declared so the case lists show it before the case is loaded, with its verification line."""
        return notice_for(self.dir)

    def available(self) -> tuple[bool, str]:
        d = self.dir
        ok = (d / "case.npz").is_file() and (d / "case.json").is_file()
        return (True, "") if ok else (False, f"{d.name}/case.npz missing: {_how_to_get()}")

    def sources(self) -> list:
        folders = [self._dir] if self._dir is not None else [paths.OUT, asset_case_dir()]
        files = [d / f for d in folders if d is not None for f in ("case.npz", "case.json")]
        root = asset_root(self.dir)
        return files + [verification_file()] + ([root / "verification.json"] if root is not None else [])

    def load(self) -> Case:
        d = self.dir
        z = np.load(d / "case.npz")
        m = json.loads((d / "case.json").read_text())
        case = Case(
            id=self.id, name=self.title, base_mva=100.0, bus=z["bus"], gen=z["gen"], branch=z["branch"].copy(),
            bus_names=m["bus_name"], bus_lon=np.array(m["bus_lon"]), bus_lat=np.array(m["bus_lat"]), geo=True,
            bus_sub=np.array(m["bus_sub"]), sub_names={int(k): v for k, v in m["sub_names"].items()},
            area_names={1: "ERCOT"}, zone_names={1: "ERCOT"},
            branch_kind=np.array(m["branch_kind"], dtype=object), branch_ckt=m["branch_ckt"], gen_fuel=m["gen_fuel"],
            meta={"source": d.name, "terms": terms(m.get("report") or {}), "notice": notice_for(d),
                  "branch_type": m["branch_type"], "branch_km": m["branch_km"], "branch_comp": m["branch_comp"],
                  "branch_path": m["branch_path"], "bus_kind": m["bus_kind"], "gen_name": m["gen_name"],
                  "gen_place": m["gen_place"], "gen_dist_m": m["gen_dist_m"], "build": m["report"]},
        )
        # every shunt in this case is synthetic (`reactive.py`): a modelling assumption, not real equipment
        case.meta["bus_shunt_synthetic_mvar"] = m.get("bus_shunt_synthetic_mvar") or [0.0] * len(m["bus_name"])
        case.meta["bus_shunt_tier"] = ["synthetic" if v > 0 else "" for v in case.meta["bus_shunt_synthetic_mvar"]]
        case.meta["pmax_nameplate"] = np.array(m["gen_nameplate"], float)
        tie = np.array([f == "dctie" for f in case.gen_fuel], dtype=bool)
        case.gen[~tie, PMIN] = 0.0  # a tie keeps its fixed schedule (Pmin = Pmax)
        case.meta["cost_models"] = {"studio": studio_gencost(case)}
        case.meta["cost_models"]["studio"][tie, 4:] = 0.0
        case.gencost = case.meta["cost_models"]["studio"]
        case.meta["costs"] = "studio"
        return case


__all__ = ["ErcotPublicProvider", "CASE_ID", "NOTICE", "MATCHED_MEANS", "TERMS", "terms", "default_dir",
           "verification_file", "verification_line", "notice_for"]
