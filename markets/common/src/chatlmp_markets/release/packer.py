"""Pack build folders into release assets: one deterministic `.tar.gz` per asset, and `pins.json` beside them.

A build is packed only when its report says it was not enriched: the East build's `run_report.json`, the West's (or a
registered builder's) `report.json`, must carry an empty `"enriched"` list. An enriched build holds labels derived
from ISO files, which are never published; a report without the key is an unknown build, refused too. The East and
West builds must also say that no asset-shaping table was replaced by a user's file (an empty `"replaced"` list,
`network.provenance`), and every build must name its sources: the East and West builds through `layout.BUILD_SOURCES`,
a registered builder through `register_builder(sources=...)` or its report's `"sources"`. An asset with no sources is
refused, so no credit a source requires is ever left out.

What the packer adds to the build's files, so a case taken out of its asset still carries its terms:
- each East or West case's `case.json` gets `meta.terms` (the OpenStreetMap credit, the ODbL share-alike offer and the
  extract's date) and `meta.osm_extract`;
- each case's `report.json` gets the build's `enriched` list when it lacks one;
- `asset.json` gets `enriched`, the sources with what each decides, its vintage and (where given) its publication
  date, `checked_with` (sources a build only checked itself against: nothing from them is in the asset) and `files`
  (every file the asset holds, which a later fetch or build may replace and nothing else);
- a registered build's own `ATTRIBUTION.txt` beside its case is packed with it;
- a market asset gets the market's publishable `verification.json` at its top: the one given for it, else the one
  committed with the market's package (`markets/<market>/verification.json` in a checkout), but only when it measured
  this build (its `case.fingerprint` is the fingerprint of a case folder of the builds packed): a verification of
  another build is refused when given and left out, with the reason in the pins' `verification`, when committed;
- the `east` and `west` assets get the build's N1-N4 network checks, `network-checks/<market>.json` for each market
  whose own build it is (`network.checks`, measured on that build), so `markets verify` can read them beside the core.
"""
from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import io
import json
import os
import re
import tarfile
import tempfile
from pathlib import Path
from typing import Iterable, Mapping

from .layout import (BUILD_CHECKS, BUILD_SOURCES, BUILD_USE, CORES, FORMAT, INPUT_OF, LAYOUT, LICENCE, NETWORK_CHECKS,
                     ODBL_URL, PACKED_CASE_FILES, PLACEHOLDER_BUILDS, RELEASE, SOURCE_INFO, VERIFICATION, ReleaseError,
                     builder_path, builder_sources, check_sources, notice, vintage)

CASE_FILES = PACKED_CASE_FILES  # copied from each case folder when present
REQUIRED = ("case.npz", "case.json")
REPORTS = ("run_report.json", "report.json")  # a build's own report, the first found
OSM_COPYRIGHT = "https://www.openstreetmap.org/copyright"
# A publication date: YYYY-MM-DD, or YYYY-MM or YYYY when only the month or the year is on record
DATE = re.compile(r"^\d{4}(-(0[1-9]|1[0-2])(-(0[1-9]|[12]\d|3[01]))?)?$")
FULL_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Where a checkout keeps each market's committed `verification.json` (`<repo>/markets/<market>/`), found from this
# file's place in it; an installed wheel has none, and then nothing committed is packed.
COMMITTED = Path(__file__).resolve().parents[4]


def asset_file(asset: str, release: str) -> str:
    from chatlmp import brand

    return f"{brand.COMMAND}-network-{asset}-{release}.tar.gz"


def case_terms(extract: str | None) -> str:
    """The terms every case built from OpenStreetMap carries in `meta.terms`: the credit, the extract and the
    share-alike offer, so a case file taken out of its asset still says them."""
    when = f", from the OpenStreetMap extract of {extract}" if extract else " (the extract's date was not recorded)"
    return (f"Network data © OpenStreetMap contributors ({OSM_COPYRIGHT}){when}. This case is a database derived from "
            f"OpenStreetMap and is offered under the Open Database License 1.0 ({ODBL_URL}): if you share it, or a "
            "database adapted from it, keep this notice and offer the adapted database under the ODbL.")


def build_report(build: str, folder: Path) -> dict:
    """The build's report, refused unless it says it was not enriched (and, for the East and West builds, that no
    asset-shaping table was replaced)."""
    for name in REPORTS:
        p = folder / name
        if p.is_file():
            break
    else:
        raise ReleaseError(f"the {build} build at {folder} has no {' or '.join(REPORTS)}: not a finished build",
                           "missing", "run the whole build, then pack it")
    try:
        report = json.loads(p.read_text())
    except (OSError, ValueError) as e:
        raise ReleaseError(f"{p}: cannot be read: {e}", "invalid") from None
    if not isinstance(report, dict) or "enriched" not in report:
        raise ReleaseError(f"the {build} build's {p.name} does not say whether it was enriched: an unknown build is "
                           "never packed", "enriched", "rebuild it with the current builder, with no enrichment")
    if report["enriched"] != []:
        raise ReleaseError(f"the {build} build was enriched with {report['enriched']!r}: it holds ISO-derived labels "
                           "and is never published", "enriched", "rebuild it without --enrich (an enrichment stays on "
                                                                 "your machine)")
    if build in BUILD_SOURCES and "replaced" not in report:
        raise ReleaseError(f"the {build} build's {p.name} does not say whether a table was replaced: an unknown build "
                           "is never packed", "enriched", "rebuild it with the current builder")
    if report.get("replaced"):
        raise ReleaseError(f"the {build} build read {', '.join(map(str, report['replaced']))} from your own files "
                           "instead of the package's: the packer cannot tell where they came from, so it is a local "
                           "build and never packed", "enriched",
                           "rebuild without those inputs (the packaged tables and footprints drawn from EIA-861)")
    finished = dt.datetime.fromtimestamp(p.stat().st_mtime, dt.timezone.utc).date().isoformat()
    report["_built"] = report.get("built") or finished  # the day the build wrote its report, unless it says
    return report


def _find(report: dict, key: str):
    if report.get(key):
        return report[key]
    for v in report.values():
        if isinstance(v, dict) and v.get(key):
            return v[key]
    return None


def _extract(report: dict, given: str | None) -> str | None:
    """The OpenStreetMap extract a build read: the date its report records; else the date packing was given; else what
    the report says of it (a builder that records only the file it read, ERCOT's, says "GeoPackage <name>")."""
    got = _find(report, "osm_extract")
    if got and FULL_DATE.match(str(got)):
        return got
    return given or got


def _vintage(report: dict, source_id: str, extract: str | None) -> str | None:
    if source_id == "osm":
        return extract
    key = INPUT_OF.get(source_id)
    got = (report.get("inputs") or {}).get(key) if key else None
    if not isinstance(got, dict):
        return None
    if got.get("vintage"):
        return got["vintage"]
    years = sorted({y for y in (vintage(f.strip()) for f in str(got.get("file") or "").split(",")) if y})
    return ", ".join(years) or None


def _dates(values: Mapping[str, str] | None, what: str) -> dict[str, str]:
    """`--vintage` / `--published` values: a known source id mapped to text (a publication date as YYYY-MM-DD, or
    YYYY-MM or YYYY when only the month or the year is on record)."""
    out = {}
    for sid, v in (values or {}).items():
        if not isinstance(v, str) or not v.strip():
            raise ReleaseError(f"--{what} {sid}: give a value", "invalid")
        if what == "published" and not DATE.match(v.strip()):
            raise ReleaseError(f"--published {sid}={v}: a publication date is YYYY-MM-DD (or YYYY-MM, or YYYY, when "
                               "only the month or the year is on record)", "invalid")
        out[str(sid)] = v.strip()
    return out


def build_sources(build: str, report: dict, extract: str | None, *, vintages: Mapping[str, str] | None = None,
                  published: Mapping[str, str] | None = None) -> tuple[list[dict], list[dict]]:
    """(what the build reads into its cases, what it only checked itself against) as source entries with `use`,
    `vintage` and, where `published` gives one, `published`; refused when the build names no sources. `vintages`
    gives a source's vintage where the build's report cannot (the TIGER/Line year the GeoPackage was made with)."""
    vintages, published = vintages or {}, published or {}

    def entry(s: str) -> dict:
        e = {"id": s, **SOURCE_INFO[s], "vintage": vintages.get(s) or _vintage(report, s, extract)}
        if BUILD_USE.get((build, s)):
            e["use"] = f"{e['use']}; {BUILD_USE[(build, s)]}"
        if published.get(s):
            e["published"] = published[s]
        return e

    if build in BUILD_SOURCES:
        return [entry(s) for s in BUILD_SOURCES[build]], [entry(s) for s in BUILD_CHECKS.get(build, ())]
    declared = builder_sources(build) or (check_sources(report["sources"], where=f"the {build} build's report")
                                          if report.get("sources") else None)
    if not declared:
        raise ReleaseError(f"the {build} build names no sources: an asset is never packed without the credits its "
                           "sources require", "invalid",
                           f"its package declares them: register_builder({build!r}, ..., sources=[...]) or a "
                           "\"sources\" list in the build's report.json")
    out = []
    for s in declared:
        s = dict(s)
        if s["id"] == "osm" and not s.get("vintage") and extract and FULL_DATE.match(str(extract)):
            s["vintage"] = extract  # the extract's date, as the East and West builds' OpenStreetMap rows give it
        if vintages.get(s["id"]):
            s["vintage"] = vintages[s["id"]]
        if published.get(s["id"]):
            s["published"] = published[s["id"]]
        out.append(s)
    return out, []


def _merge(lists: Iterable[list[dict]]) -> list[dict]:
    """Sources by id, in first-seen order; two builds' vintages of one source are joined, and so are the parts of its
    `use` one build adds (`layout.BUILD_USE`)."""
    out: dict[str, dict] = {}
    for lst in lists:
        for s in lst:
            have = out.get(s["id"])
            if have is None:
                out[s["id"]] = dict(s)
                continue
            if s.get("vintage") and s["vintage"] not in str(have.get("vintage") or ""):
                have["vintage"] = ", ".join(v for v in (have.get("vintage"), s["vintage"]) if v)
            if s.get("use"):
                parts = str(have.get("use") or "").split("; ")
                have["use"] = "; ".join([p for p in parts if p] + [p for p in s["use"].split("; ") if p not in parts])
    return list(out.values())


def _row(s: dict) -> str:
    v = f" ({s['vintage']})" if s.get("vintage") else ""
    credit = s["attribution"] + (f", published {s['published']}" if s.get("published") else "")
    return f"| {s['name']}{v} | {s.get('use', '')} | {s['licence']} | {credit} | {s['url']} |"


_CC = re.compile(r"^CC-(BY(?:-(?:SA|NC|ND))*)-(\d+\.\d+)$", re.I)


def cc_uri(licence: str) -> str | None:
    """The Creative Commons licence's address for an SPDX-style id (`CC-BY-4.0` →
    https://creativecommons.org/licenses/by/4.0/), or None for another licence."""
    m = _CC.match(str(licence).strip())
    return f"https://creativecommons.org/licenses/{m.group(1).lower()}/{m.group(2)}/" if m else None


def _is_eia(s: dict) -> bool:
    return "Energy Information Administration" in str(s.get("attribution", ""))


def attribution(asset: str, release: str, sources: list[dict], checked: list[dict] = (), *,
                verification: bool = False, network_checks: Iterable[str] = ()) -> str:
    """The asset's ATTRIBUTION.md: the notice, the ODbL terms (what a user who shares the files, or publicly uses
    results from them, must do), a CC-BY sentence with the licence's address when a source asks for one, and every
    source's attribution, vintage and what it decides in the asset; then what else the asset holds (its verification,
    its network checks)."""
    rows = "\n".join(_row(s) for s in sources)
    cc = [s for s in sources if str(s.get("licence", "")).upper().startswith("CC-BY")]
    cc_text = ("\n\n" + " ".join(f"{s['name']} is used under {s['licence']}: {s['attribution']}"
                                 + (f" (the licence: {cc_uri(s['licence'])})"
                                    if cc_uri(s["licence"]) and cc_uri(s["licence"]) not in s["attribution"] else "")
                                 + "."
                                 for s in cc)
               + " Keep these credits with the files and with anything you make from them; the table below says what "
                 "this asset holds from each.") if cc else ""
    eia = [s for s in [*sources, *checked] if _is_eia(s)]
    eia_text = ("\n\nEIA asks that a credit of its data include the publication date. The table gives it where the "
                "release recorded one; otherwise it gives the data year, and EIA's page for the form (its address in "
                "the table) gives the publication date of that year's data.") if eia and any(
        not s.get("published") for s in eia) else ""
    if not eia_text and any(not FULL_DATE.match(str(s.get("published"))) for s in eia):
        eia_text = ("\n\nEIA asks that a credit of its data include the publication date. Where the table gives only a "
                    "year or a month, no exact day was on record when this release was packed; EIA's page for the form "
                    "(its address in the table) gives it.")
    checked_text = ("\n\n## Used only to check the build\n\nNothing from these is in the network files of this "
                    "asset.\n\n| Source | What the build checks with it | Licence | Attribution | Where |\n"
                    "|---|---|---|---|---|\n" + "\n".join(_row(s) for s in checked)) if checked else ""
    extra = []
    if verification:
        extra.append("`verification.json` is the market's published verification, measured on the build this asset was "
                     "packed from (its `case.fingerprint` is that build's case); its own `notice` names the sources it "
                     "read, and its label says what the case is consistent with, not that it matches the operator's "
                     "network.")
    nets = list(network_checks)
    if nets:
        extra.append(f"`{NETWORK_CHECKS}/<market>.json` ({', '.join(nets)}) holds the build's N1-N4 checks for each "
                     "market, measured on this build: its circuit- or route-km against OpenStreetMap's raw lines "
                     "(ODbL, as above), its ties against EIA-930's published neighbour pairs (public domain) and, for "
                     "N2, the published circuit-km totals each entry names with its source.")
    extra_text = ("\n\n## Also in this asset\n\n" + "\n\n".join(extra)) if extra else ""
    return f"""# Attribution and licence: the `{asset}` network asset, release {release}

{notice(asset)}

## Licence

Network data © OpenStreetMap contributors, available under the Open Database License (ODbL) 1.0. The network files in
this asset (`cases/*/case.npz`, `case.json` and `report.json`) are a database derived from OpenStreetMap and are
themselves offered under the ODbL 1.0. The licence text is not bundled; read it at
{ODBL_URL}

If you share these files or a database adapted from them, keep this attribution and offer the adapted database under
the ODbL. If you publicly use results you compute from them (produced works, in the ODbL's terms), the results must
carry a notice that they contain information from OpenStreetMap, available under the ODbL 1.0; and if the results come
from a database you adapted from these files, you must also offer their recipients that adapted database, or a file of
your changes or of how you made them, in a machine-readable form (ODbL sections 4.3 and 4.6). The software that reads
the files is licensed separately (Apache-2.0).{cc_text}

No grid operator's file, and nothing read from one, is in this asset: a build enriched with an operator's files is
never packed. The operators' own price, node and constraint files are yours to download under each operator's terms.

## Sources

| Source | What it decides in this asset | Licence | Attribution | Where |
|---|---|---|---|---|
{rows}{eia_text}{checked_text}{extra_text}
"""


def _tar(dest: Path, entries: list[tuple[str, bytes | Path]]) -> tuple[str, int]:
    """Write `entries` (archive name, bytes or a file) as a deterministic gzip tar at `dest`: its sha256 and size."""
    dirs = {"/".join(a.split("/")[:i]) for a, _ in entries for i in range(1, a.count("/") + 1)}
    items = sorted([(d, None) for d in dirs] + list(entries), key=lambda e: e[0])
    fd, tmp = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".part", dir=dest.parent)
    try:
        with os.fdopen(fd, "wb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0, compresslevel=9) as gz:
                with tarfile.open(fileobj=gz, mode="w", format=tarfile.PAX_FORMAT) as tar:
                    for name, src in items:
                        ti = tarfile.TarInfo(name)
                        ti.mtime, ti.uid, ti.gid, ti.uname, ti.gname = 0, 0, 0, "", ""
                        if src is None:
                            ti.type, ti.mode = tarfile.DIRTYPE, 0o755
                            tar.addfile(ti)
                        elif isinstance(src, bytes):
                            ti.mode, ti.size = 0o644, len(src)
                            tar.addfile(ti, io.BytesIO(src))
                        else:
                            ti.mode, ti.size = 0o644, src.stat().st_size
                            with open(src, "rb") as f:
                                tar.addfile(ti, f)
        os.chmod(tmp, 0o644)  # a release asset is published: readable by all (mkstemp makes it the owner's only)
        os.replace(tmp, dest)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    h = hashlib.sha256()
    with open(dest, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest(), dest.stat().st_size


def _json_bytes(doc) -> bytes:
    return (json.dumps(doc, indent=1, ensure_ascii=False) + "\n").encode()


def _stamped_case(path: Path, extract: str | None) -> bytes:
    """An East or West case's `case.json` with `meta.terms` and `meta.osm_extract` set (`case_terms`)."""
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise ReleaseError(f"{path}: cannot be read: {e}", "invalid") from None
    meta = doc.setdefault("meta", {})
    meta["terms"] = case_terms(extract)
    if extract:
        meta["osm_extract"] = extract
    return _json_bytes(doc)


def _stamped_report(path: Path, enriched: list) -> bytes | Path:
    """A case's `report.json` with the build's `enriched` list added when it has none."""
    try:
        doc = json.loads(path.read_text())
    except (OSError, ValueError):
        return path
    if not isinstance(doc, dict) or "enriched" in doc:
        return path
    return _json_bytes({"enriched": list(enriched), **doc})


# ---- the verification a market asset carries ------------------------------------------------------------------------
class _Fingerprints:
    """The fingerprints (`verify.caseio.fingerprint`) of the case folders of the builds packed, computed once each and
    only when a verification is to be checked."""

    def __init__(self):
        self._got: dict[Path, str | None] = {}

    def of(self, folder: Path) -> str | None:
        if folder not in self._got:
            from chatlmp_markets.verify.caseio import fingerprint

            try:
                self._got[folder] = fingerprint(folder) if (folder / "case.npz").is_file() else None
            except Exception:  # noqa: BLE001 - an unreadable case matches no verification; packing refuses it anyway
                self._got[folder] = None
        return self._got[folder]


def _candidates(asset: str, builds: Mapping[str, Path]) -> list[Path]:
    """The case folders a verification of `asset` may have measured: each of its builds' core, and its own cases."""
    out = []
    for p in LAYOUT[asset]:
        base = builds[p.build]
        out += [base / builder_path(p.build), base / (p.path or builder_path(p.build))]
    return list(dict.fromkeys(out))


def _verification(path: Path | str, asset: str, builds: Mapping[str, Path], prints: _Fingerprints, *,
                  committed: bool) -> tuple[bytes | None, str]:
    """A `verification.json` to pack for `asset`: (its bytes, what was done) when it is readable, the asset's market,
    valid by the verifier's schema, marked publishable and measured on one of the builds packed (its
    `case.fingerprint`). A given file failing any of these is refused; a committed one that measured another build is
    left out (None) with the reason, as a local build from other inputs is not what it measured."""
    p = Path(path)
    where = f"the committed markets/{asset}/{VERIFICATION}" if committed else f"--verification {asset}={p}"
    try:
        doc = json.loads(p.read_text())
    except (OSError, ValueError) as e:
        raise ReleaseError(f"{where}: cannot be read: {e}", "invalid") from None
    case = doc.get("case") if isinstance(doc, dict) and isinstance(doc.get("case"), dict) else {}
    fp = case.get("fingerprint")
    ours = bool(fp) and any(prints.of(c) == fp for c in _candidates(asset, builds))
    why = f"it measured another build (case fingerprint {str(fp)[:12]}), not one of the builds packed here"
    if committed and not ours:  # a committed file of another build is not this asset's, whatever it holds
        return None, f"not packed: {where} {why}"
    from chatlmp_markets.verify.schema import validate

    errs = validate(doc) if isinstance(doc, dict) else ["not a JSON object"]
    if errs:
        raise ReleaseError(f"{where}: not a valid verification file: {'; '.join(errs)}", "invalid")
    if doc.get("market") not in (None, asset):
        raise ReleaseError(f"{where}: the verification of {doc.get('market')!r}, not of {asset!r}", "invalid")
    if doc.get("publishable") is not True:
        raise ReleaseError(f"{where}: not publishable (it holds a figure that stays on your machine)", "invalid",
                           "pack only a verification file marked publishable: true")
    if not ours:
        raise ReleaseError(f"{where}: {why}", "invalid",
                           "verify the case built from these builds, or pack without --verification")
    return _json_bytes(doc), f"packed: {where}"


def committed_verification(asset: str) -> Path | None:
    """The market's committed `verification.json` in this checkout (`markets/<asset>/verification.json`), or None (an
    installed wheel, the two cores, or a market without one)."""
    if asset in CORES or not (COMMITTED / "common" / "src" / "chatlmp_markets").is_dir():
        return None
    p = COMMITTED / asset / VERIFICATION
    return p if p.is_file() else None


# ---- the network checks an East or West asset carries ---------------------------------------------------------------
def _network_checks(asset: str, builds: Mapping[str, Path], built: str) -> dict[str, bytes]:
    """`<market>.json` → its bytes: the N1-N4 checks (`network.checks.market_checks`) of every market whose own build
    is the core `asset`, measured on the builds packed, stamped with the build's day (so packing stays deterministic).
    A market none of whose checks could be measured (the build kept no gate or assignment files) is left out."""
    from chatlmp_markets.network import checks as NC

    own = {m: LAYOUT[m][0].build for m in NC.MARKETS if m in LAYOUT}
    docs = NC.market_checks(builds.get("east"), builds.get("west"))
    out = {}
    for m, doc in docs.items():
        if own.get(m) != asset:
            continue
        if all(c.get("status") == "not_measured" for c in doc["checks"].values()):
            continue
        doc = {**doc, "built": built}
        out[f"{m}.json"] = (json.dumps(NC._clean(doc), indent=1, allow_nan=False) + "\n").encode()
    return out


def pack(build_dirs: Mapping[str, Path | str | None], out_dir: Path | str, *, release: str,
         assets: Iterable[str] | None = None, osm_extract: str | None = None,
         verification: Mapping[str, Path | str] | None = None, committed: bool = True,
         vintages: Mapping[str, str] | None = None, published: Mapping[str, str] | None = None,
         dated: bool = False) -> dict:
    """Write one asset per name in `assets` (default: every asset) from the build folders `build_dirs`
    (`{"east": DIR, "west": DIR, "ercot": DIR}`, any of them absent) into `out_dir`, plus `pins.json`. An asset whose
    build is absent is skipped and listed under `skipped`. `osm_extract` labels the OpenStreetMap extract the builds
    read (its date) when their reports do not say. `verification` maps an asset to a publishable `verification.json`
    packed at its top; with `committed` (the default) a market asset not in it gets its committed one when that
    measured these builds. `vintages` and `published` map a source id to its vintage (where a build's report cannot
    give it) and to its publication date; with `dated` (a release, as `python -m chatlmp_markets.release pack` packs
    one) an EIA source without its publication date is refused, since EIA asks a credit of its data to include it.
    Returns the pins: `{"format", "release", "assets": {name: {"file", "sha256", "bytes"}}, "skipped": {name: reason},
    "verification": {name: what was packed, or why not}}`."""
    if not isinstance(release, str) or not RELEASE.match(release):
        raise ReleaseError(f"release {release!r}: letters, digits, '.', '_' and '-' only", "invalid")
    names = list(dict.fromkeys(assets)) if assets is not None else list(LAYOUT)
    unknown = [a for a in names if a not in LAYOUT]
    if unknown:
        raise ReleaseError(f"no layout for asset(s) {', '.join(unknown)}", "unknown", f"the assets: {', '.join(LAYOUT)}")
    extra = sorted(set(verification or {}) - set(names))
    if extra:
        raise ReleaseError(f"--verification for {', '.join(extra)}, which is not packed here", "invalid")
    vintages, published = _dates(vintages, "vintage"), _dates(published, "published")
    builds = {k: Path(v) for k, v in build_dirs.items() if v is not None and Path(v).is_dir()}
    used = {p.build for a in names for p in LAYOUT[a]} & set(builds)
    reports = {b: build_report(b, builds[b]) for b in sorted(used)}  # every build is checked before anything is written
    extracts_of = {b: _extract(r, osm_extract) for b, r in reports.items()}
    sources_of = {b: build_sources(b, reports[b], extracts_of[b], vintages=vintages, published=published)
                  for b in sorted(used)}
    read = {s["id"] for made, checked in sources_of.values() for s in [*made, *checked]}
    stray = sorted((set(vintages) | set(published)) - read)
    if stray:
        raise ReleaseError(f"--vintage/--published for {', '.join(stray)}: no build packed here reads such a source",
                           "invalid", f"the sources: {', '.join(sorted(read))}")
    undated = sorted({s["id"] for made, checked in sources_of.values() for s in [*made, *checked]
                      if _is_eia(s) and not s.get("published")})
    if dated and undated:
        raise ReleaseError(f"{', '.join(undated)}: no publication date, which EIA asks a credit of its data to include",
                           "invalid", " ".join(f"--published {s}=YYYY-MM-DD" for s in undated)
                           + " (the date EIA published the data year the build read, from the form's page)")
    prints = _Fingerprints()
    complete = [a for a in names if not ({p.build for p in LAYOUT[a]} - set(builds))]
    verified: dict[str, tuple[bytes | None, str]] = {}
    for a in complete:  # every verification is checked before anything is written
        if a in (verification or {}):
            verified[a] = _verification(verification[a], a, builds, prints, committed=False)
        elif committed and committed_verification(a) is not None:
            verified[a] = _verification(committed_verification(a), a, builds, prints, committed=True)
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    pinned: dict[str, dict] = {}
    skipped: dict[str, str] = {}
    for asset in names:
        parts = LAYOUT[asset]
        absent = sorted({p.build for p in parts} - set(builds))
        if absent:
            skipped[asset] = f"no {' or '.join(absent)} build"
            continue
        entries: list[tuple[str, bytes | Path]] = []
        cases: dict[str, str] = {}
        for p in parts:
            src = builds[p.build] / (p.path or builder_path(p.build))
            missing = [f for f in REQUIRED if not (src / f).is_file()]
            if missing:
                raise ReleaseError(f"the {p.build} build has no {', '.join(missing)} in {src}: an incomplete build",
                                   "missing", "run the whole build, then pack it")
            for f in CASE_FILES:
                if not (src / f).is_file():
                    continue
                if f == "case.json" and p.build in PLACEHOLDER_BUILDS:
                    body: bytes | Path = _stamped_case(src / f, extracts_of[p.build])
                elif f == "report.json":
                    body = _stamped_report(src / f, reports[p.build]["enriched"])
                else:
                    body = src / f
                entries.append((f"{asset}/cases/{p.folder}/{f}", body))
            cases[p.case] = f"cases/{p.folder}"
        used_builds = list(dict.fromkeys(p.build for p in parts))
        used_reports = [reports[b] for b in used_builds]
        built = max(r["_built"] for r in used_reports)
        extracts = sorted({str(extracts_of[b]) for b in used_builds if extracts_of[b]})
        sources = _merge(sources_of[b][0] for b in used_builds)
        checked = _merge(sources_of[b][1] for b in used_builds)
        body_v = verified.get(asset, (None, ""))[0]
        if body_v is not None:
            entries.append((f"{asset}/{VERIFICATION}", body_v))
        nets = _network_checks(asset, builds, built) if asset in CORES else {}
        entries += [(f"{asset}/{NETWORK_CHECKS}/{n}", b) for n, b in sorted(nets.items())]
        entries.append((f"{asset}/ATTRIBUTION.md", attribution(
            asset, release, sources, checked, verification=body_v is not None,
            network_checks=[n.removesuffix(".json") for n in sorted(nets)]).encode()))
        info = {"format": FORMAT, "asset": asset, "release": release, "built": built, "licence": LICENCE, "cases": cases,
                "osm_extract": ", ".join(extracts) if extracts else None, "enriched": [],
                "sources": sources, "checked_with": checked, "notice": notice(asset),
                "files": sorted(n.split("/", 1)[1] for n, _ in entries)}
        entries.append((f"{asset}/asset.json", _json_bytes(info)))
        file = asset_file(asset, release)
        sha, size = _tar(out / file, entries)
        pinned[asset] = {"file": file, "sha256": sha, "bytes": size}
    doc = {"format": FORMAT, "release": release, "assets": pinned, "skipped": skipped,
           "verification": {a: why for a, (_, why) in sorted(verified.items())}}
    fd, tmp = tempfile.mkstemp(prefix=".pins.", suffix=".part", dir=out)
    with os.fdopen(fd, "w") as f:
        f.write(json.dumps(doc, indent=1) + "\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, out / "pins.json")
    return doc
