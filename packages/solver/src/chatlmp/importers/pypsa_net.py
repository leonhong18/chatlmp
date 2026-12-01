"""PyPSA networks as uploaded cases: a netCDF file (`n.export_to_netcdf`, with its `.gs.json.gz` sidecar when it has
one) or a CSV folder (`n.export_to_csv_folder`, uploaded as its files or a zip of them). docs/import.md, docs/pypsa.md.

A network Chat LMP wrote (`cases export --to pypsa`, `pypsa_model.io.save`) carries `n.meta["gs"]` and its `gs_`
columns, and `io.save` stamps it with its network fingerprint. An unchanged export (the stamp matches, one snapshot,
no time series, no component Chat LMP does not read) opens exactly as written: the case id and name become the
upload's, nothing else changes, so an export and its import have equal frames. An export changed in PyPSA since, or a
Chat LMP network in a CSV folder (not an exact copy), keeps its `gs_` columns and metadata but goes through the
conversions below, which fill in what new elements lack and report what they change.

Any other PyPSA network is made into one the array view reads exactly (`normalize`), and every approximation goes
into the import report:

- only the first snapshot is read: each time-varying input (`p_max_pu`, `p_set`, …) takes its value there;
- standard line and transformer types are resolved into `r`, `x`, `b` (PyPSA's own `apply_line_types` and
  `apply_transformer_types`); `s_max_pu` is folded into `s_nom` (a transformer's per-unit impedances are rescaled to
  keep the physical ones); line and transformer conductance `g` is dropped (MATPOWER's branch has none); a
  transformer's tap on the to side becomes the same transformer turned round; PyPSA's T model is solved as π;
- buses whose carrier is not AC are removed with every element on them;
- a `Link` becomes fixed injections at its ports (loads `<link>:0`, `<link>:1`, … from `p_set`), as HVDC in the
  CGMES importer; a `StorageUnit` becomes a unit with Pmin = −Pmax (no state of charge); `Store`, `Process` and global
  constraints are skipped with counts;
- buses get numbers (their name where it is a unique positive integer), areas from a `country` column, voltage limits
  0.9-1.1 pu where the file has none; parallel branches circuits 1, 2, …; units without costs get the studio fuel
  table, as for every upload.

Upload safety: only a `.nc` file with netCDF's own signature is read, and only as netCDF (`import_from_netcdf`),
whatever PyPSA's name-based dispatch would do; PyPSA's HDF5 and Excel files are refused before any reader sees them
(`refusal`). A netCDF's declared sizes, a sidecar's inflated size and a CSV folder's bytes are capped. The CSV folder
is assembled once per upload and atomically (`build.built_dir`), so pool workers loading the upload together never
read a half-built folder.

PyPSA is imported lazily (`pypsa_model.pypsa`), like everywhere else.
"""
from __future__ import annotations

import functools
import json
import shutil
from pathlib import Path

import numpy as np
import pandas as pd

from ..pypsa_model import io as nio
from ..pypsa_model import pypsa, pypsa_version
from .report import ImportReport

NETCDF_MAGIC = (b"\x89HDF\r\n\x1a\n", b"CDF\x01", b"CDF\x02")  # netCDF-4 (HDF5) and classic netCDF
GZIP_MAGIC = b"\x1f\x8b"
SIDECAR = nio.SIDECAR_SUFFIX
# PyPSA's other on-disk formats: its HDF5 reader goes through PyTables (pickled object columns), its Excel reader
# through a spreadsheet engine. Neither is read here; a network comes as netCDF or a CSV folder.
REFUSED = (".h5", ".hdf5", ".hdf", ".xlsx", ".xlsm", ".xls", ".ods")
DIMENSION_LIMIT = 5_000_000  # rows along any one netCDF dimension (an 8,800-bus case has about 15,000 branches)
BYTES_LIMIT = 4 << 30  # the data a netCDF declares, before any of it is read
CSV_BYTES_LIMIT = 1 << 30  # a CSV folder's files together
# components the array view reads, and the ones PyPSA derives or ships (standard types): everything else is reported
KEPT = {"Bus", "Carrier", "Line", "Transformer", "Generator", "Load", "ShuntImpedance", "LineType", "TransformerType",
        "SubNetwork", "Shape"}
AC = {"AC", ""}
VMIN, VMAX = 0.9, 1.1
EXAMPLES = 3
FOLDER_JSON = ("meta.json", "crs.json")  # a CSV folder's network metadata and coordinate system


# ---- recognising the files ---------------------------------------------------------------------------------------
def _head(p: Path, n: int = 16) -> bytes:
    with open(p, "rb") as fh:
        return fh.read(n)


def is_netcdf(p: Path, head: bytes | None = None) -> bool:
    """A `.nc` file with netCDF's signature: both, the name alone never decides."""
    return p.suffix.lower() == ".nc" and (_head(p) if head is None else head).startswith(NETCDF_MAGIC)


def is_sidecar(p: Path, head: bytes | None = None) -> bool:
    return p.name.lower().endswith(SIDECAR) and (_head(p) if head is None else head).startswith(GZIP_MAGIC)


def refusal(p: Path, head: bytes | None = None) -> str | None:
    """Why a file that looks like a PyPSA network is not read, or None."""
    name = p.name.lower()
    if p.suffix.lower() in REFUSED:
        return ("PyPSA's HDF5 and Excel files are not read (only netCDF and CSV folders): save the network with "
                "n.export_to_netcdf(...) and upload the .nc")
    head = _head(p) if head is None else head
    if p.suffix.lower() == ".nc" and not head.startswith(NETCDF_MAGIC):
        return "not a netCDF file (it has neither netCDF's nor HDF5's signature)"
    if name.endswith(SIDECAR) and not head.startswith(GZIP_MAGIC):
        return "not a Chat LMP sidecar (it is not gzip)"
    return None


def csv_list_name(p: Path) -> str | None:
    """The component list (or `network`, `snapshots`, …) a PyPSA CSV file belongs to: `generators-p_max_pu.csv` →
    `generators`. None for other names."""
    if p.name.lower() in FOLDER_JSON:
        return p.stem.lower()
    if p.suffix.lower() != ".csv":
        return None
    stem = p.stem.lower().split("-", 1)[0]
    return stem if stem in _csv_names() else None


@functools.cache
def _csv_names() -> frozenset[str]:
    """Every list name PyPSA 1.2 writes in a CSV folder, without importing PyPSA (its component table is a CSV)."""
    import importlib.util

    spec = importlib.util.find_spec("pypsa")
    names = {"network", "snapshots", "investment_periods", "scenarios"}
    if spec is not None and spec.submodule_search_locations:
        table = Path(list(spec.submodule_search_locations)[0]) / "data" / "components.csv"
        if table.is_file():
            names |= set(pd.read_csv(table)["list_name"].dropna())
    return frozenset(names)


def csv_network_files(files: list[Path]) -> list[Path]:
    """The files of a PyPSA CSV folder among `files`: those named after a component list, when one of them is a
    `buses.csv` whose first column is `name`."""
    buses = [p for p in files if p.name.lower() == "buses.csv"]
    if not buses:
        return []
    with open(buses[0], encoding="utf-8", errors="replace") as fh:
        first = fh.readline().strip().lstrip("﻿").split(",")[0].strip('"')
    if first != "name":
        return []
    return [p for p in files if csv_list_name(p) is not None and b"\0" not in _head(p, 4096)]  # text files only


def _negated(v):
    """−v without −0.0: PyPSA's netCDF export leaves out a column whose values all equal its default, so an all-zero
    column holding a −0.0 reads back as +0.0 and the export's stamp would no longer match."""
    return 0.0 - v


def _column(df: pd.DataFrame, col: str, fill) -> None:
    """A `gs_` column with a value on every row: `fill` where it is missing (a new column, or rows added since)."""
    if col not in df:
        df[col] = fill
    else:
        df[col] = df[col].where(df[col].notna(), fill).astype(type(fill))


def _warn(report: ImportReport, message: str, key: str, items) -> None:
    """One warning for `items` (its count, the first few as examples)."""
    items = [str(x) for x in items]
    report.warn(message, key)
    w = next(w for w in report.warnings if w["key"] == key)
    w["count"], w["examples"] = max(len(items), 1), items[:EXAMPLES]


def _skip(report: ImportReport, record: str, reason: str, items) -> None:
    """`items` skipped for one reason (their count, the first few as examples)."""
    items = [str(x) for x in items]
    report.skip(record, reason, len(items))
    e = next(e for e in report.skipped if e["record"] == record and e["reason"] == reason)
    e["examples"] = (e["examples"] + items)[:EXAMPLES]


# ---- reading -------------------------------------------------------------------------------------------------------
def read_network(kind: str, paths: list[Path], case_id: str, name: str, work: Path):
    """(network, report) from a netCDF file (`kind = "pypsa"`) or a CSV folder's files (`"pypsa-csv"`)."""
    P = pypsa()
    report = ImportReport("pypsa", files=[p.name for p in paths])
    if kind == "pypsa":
        nc = [p for p in paths if not is_sidecar(p)]
        if len(nc) != 1:
            raise ValueError(f"one PyPSA netCDF file per upload ({len(nc)} given: {', '.join(p.name for p in nc)})")
        try:
            check_netcdf_sizes(nc[0])
            n = nio.load(nc[0])  # read as netCDF, the sidecar merged back (refused when it does not belong or inflates)
        except FileNotFoundError as e:  # the sidecar it names is not in the upload
            raise ValueError(str(e)) from e
        except (OSError, RuntimeError) as e:  # netCDF4's and HDF5's own errors name the file by its server path
            why = str(e).replace(str(nc[0].parent) + "/", "").replace(str(nc[0].parent), "")
            raise ValueError(f"not a readable netCDF file (damaged or truncated?): {why}") from e
        report.notes.append(f"Read {nc[0].name} with PyPSA {pypsa_version()}.")
    else:
        from .build import built_dir, stamp

        total = sum(p.stat().st_size for p in paths)
        if total > CSV_BYTES_LIMIT:
            raise ValueError(f"the CSV folder holds {total / 2**30:.1f} GB (more than {CSV_BYTES_LIMIT >> 30} GB): "
                             "refused; a netCDF is smaller")
        lowered = [p.name.lower() for p in paths]
        if len(set(lowered)) != len(lowered):
            twice = sorted({x for x in lowered if lowered.count(x) > 1})
            raise ValueError(f"two files named {twice[0]}: one PyPSA CSV folder per upload")

        def fill(tmp: Path) -> None:
            for p in paths:
                shutil.copyfile(p, tmp / p.name.lower())

        folder = built_dir(work, "csv-" + stamp(paths), fill)
        n = P.Network()
        n.import_from_csv_folder(str(folder))
        report.notes.append(f"Read a PyPSA CSV folder ({len(paths)} files) with PyPSA {pypsa_version()}.")
    report.version = str(getattr(n, "pypsa_version", "") or "") or None
    gs = n.meta.get("gs") if isinstance(n.meta, dict) else None
    if not (isinstance(gs, dict) and "format" in gs and "case" in gs):
        normalize(n, case_id, name, report)
    elif kind == "pypsa-csv":
        _csv_strings(n)
        report.warn("a CSV folder is not an exact copy (PyPSA reads its numbers back to about 1e-15, relative), so it "
                    "goes through the importer's conversions: export to netCDF (cases export --to pypsa) for an exact "
                    "round trip", "csv-inexact")
        normalize(n, case_id, name, report, native=gs)
    elif (why := changed_since_export(n, gs)) is not None:
        report.warn(f"this Chat LMP network was changed since it was exported ({why}): it goes through the "
                    "importer's conversions, which report what they change", "edited-export")
        normalize(n, case_id, name, report, native=gs)
    else:
        _adopt_native(n, gs, case_id, name, report)
    return n, report


def check_netcdf_sizes(path: Path) -> None:
    """Refuse a netCDF whose declared sizes pass the caps, before any of its data is read (xarray opens it lazily)."""
    import xarray as xr

    with xr.open_dataset(path, decode_cf=False, mask_and_scale=False, cache=False) as ds:
        for dim, size in ds.sizes.items():
            if size > DIMENSION_LIMIT:
                raise ValueError(f"{path.name} declares {size:,} rows along {dim!r} (more than {DIMENSION_LIMIT:,}): "
                                 "refused")
        if ds.nbytes > BYTES_LIMIT:
            raise ValueError(f"{path.name} declares {ds.nbytes / 2**30:.1f} GB of data (more than "
                             f"{BYTES_LIMIT >> 30} GB): refused")


def changed_since_export(n, gs: dict) -> str | None:
    """Why a network carrying Chat LMP's metadata is not an unchanged export, or None when it is: its stamp (the
    network fingerprint `io.save` wrote) matches, it has one snapshot and no time series, and every component it has
    rows of is one the array view reads."""
    from ..pypsa_model.fingerprint import network_fingerprint

    if len(n.snapshots) != 1:
        return f"{len(n.snapshots)} snapshots"
    series = sorted(f"{c.list_name}_t.{a}" for c in n.components for a, df in c.dynamic.items() if len(df.columns))
    if series:
        return "time series " + ", ".join(series[:3])
    extra = sorted(c.name for c in n.components if c.name not in KEPT and len(c.static))
    if extra:
        return "components " + ", ".join(extra)
    if not gs.get("stamp"):
        return "it carries no export stamp"
    if network_fingerprint(n, length=64) != gs["stamp"]:
        return "its elements or metadata differ from the export's stamp"
    return None


def _native_meta(gs: dict, case_id: str, name: str, report: ImportReport) -> dict:
    """A Chat LMP network's `n.meta["gs"]` for the upload: its id and name, where it came from, the rest kept."""
    from ..pypsa_model.build import FORMAT

    if gs.get("format") != FORMAT:
        report.warn(f"written in Chat LMP network format {gs.get('format')} (this release reads {FORMAT})",
                    "gs-format")
    from ..pypsa_model.meta import RUNTIME

    info = dict(gs["case"])
    meta = dict(gs.get("meta") or {})
    for key in RUNTIME:
        if key in meta:
            del meta[key]
            report.warn(f"the file's metadata holds {key!r}, a session's edits for its pool workers to replay: dropped, "
                        "so every analysis solves the network as written", f"gs-runtime-{key}")
    meta["exported_from"] = {"case": info.get("id"), "name": info.get("name"), "stamp": gs.get("stamp"),
                             "source_label": meta.get("source_label"), "source_format": meta.get("source_format")}
    meta["source_format"] = "pypsa"
    meta.setdefault("placement", "file")  # the positions are the file's (a built-in case has no placement entry)
    info.update({"id": case_id, "name": name or info.get("name") or case_id})
    out = {**gs, "case": info, "meta": meta}
    out.pop("stamp", None)
    return out


def _adopt_native(n, gs: dict, case_id: str, name: str, report: ImportReport) -> None:
    """An unchanged Chat LMP export: the upload's id and name, the rest as written."""
    from ..pypsa_model.meta import RUNTIME

    dropped = [k for k in RUNTIME if k in (gs.get("meta") or {})]  # what _native_meta drops (and warns of)
    n.meta = {**n.meta, "gs": _native_meta(gs, case_id, name, report)}
    _count(n, report)
    source = f"A Chat LMP network (from case {n.meta['gs']['meta']['exported_from']['case']!r})"
    if dropped:
        report.notes.append(f"{source}: opened with its gs_ columns, metadata and cost models, except the session state "
                            f"its metadata carried ({', '.join(map(repr, dropped))}), which was dropped (see the "
                            "warnings).")
    else:
        report.notes.append(f"{source}: opened as written, with its gs_ columns, metadata and cost models.")


STRING_COLUMNS = ("gs_name", "gs_ckt", "gs_gencost", "gs_std_type", "gs_link")


def _csv_strings(n) -> None:
    """The builder's string columns as strings again: a CSV reads "1" back as 1 and "" as NaN."""
    def text(x) -> str:
        if x is None or (isinstance(x, float) and np.isnan(x)):
            return ""
        if isinstance(x, float) and x.is_integer():
            return str(int(x))
        return str(x)

    for c in n.components:
        df = c.static
        for col in df.columns:
            if col in STRING_COLUMNS or col.startswith("gs_cost_"):
                df[col] = [text(x) for x in df[col].tolist()]


def _count(n, report: ImportReport) -> None:
    for comp, label in (("Bus", "buses"), ("Line", "lines"), ("Transformer", "transformers"),
                        ("Generator", "generators"), ("Load", "loads"), ("ShuntImpedance", "shunts")):
        k = len(n.c[comp].static)
        if k:
            report.count(label, k)


# ---- making a foreign network one the view reads exactly ----------------------------------------------------------
def normalize(n, case_id: str, name: str, report: ImportReport, native: dict | None = None) -> None:
    """Make any PyPSA network one the array view reads exactly, in place (see the module docstring). `native` is the
    `n.meta["gs"]` of a Chat LMP network that changed since its export: its `gs_` columns and metadata are kept,
    and only what new elements lack is filled in."""
    keep = native is not None
    _first_snapshot(n, report)
    dead = _drop_non_ac(n, report)
    _links_to_injections(n, report, dead)
    _storage_to_units(n, report)
    _skip_unsupported(n, report)
    _branches(n, report, keep)
    _circuits(n, report)
    _units_and_loads(n, report)
    areas = _buses(n, report)
    if not len(n.buses) or not (len(n.lines) + len(n.transformers)):
        raise ValueError("no AC buses or no AC branches left to solve")
    _count(n, report)
    if not keep:
        _rows(n)
    if keep:
        gs = _native_meta(native, case_id, name, report)
        gs["areas"] = {**{str(k): v for k, v in areas.items()}, **(gs.get("areas") or {})}  # the network's win
        n.meta = {**n.meta, "gs": gs}
        return
    x, y = n.buses["x"].to_numpy(float), n.buses["y"].to_numpy(float)
    geo = bool(len(x) and np.all(np.isfinite(x) & np.isfinite(y)) and np.all(np.abs(x) <= 180)
               and np.all(np.abs(y) <= 90) and (np.any(x != 0) or np.any(y != 0))
               and str(getattr(n, "crs", "EPSG:4326")).upper().endswith("4326"))
    from ..pypsa_model.build import FORMAT

    n.meta = {**n.meta, "gs": {
        "format": FORMAT,
        "case": {"id": case_id, "name": name or n.name or case_id, "base_mva": 100.0, "geo": geo},
        "areas": {str(k): v for k, v in areas.items()}, "zones": {"1": "Zone 1"}, "subs": {},
        "gencost": {"width": 7}, "columns": {"Bus": {}, "Branch": {}, "Generator": {}},
        "meta": {"source_format": "pypsa", "pypsa_file": {"name": n.name, "pypsa_version": report.version}},
    }}


def _rows(n) -> None:
    """`gs_row` as the builder writes it (each element's row in its MATPOWER table: lines, then transformers), so an
    element added after an export is the one without it."""
    start = {"Bus": 0, "Generator": 0, "Line": 0, "Transformer": len(n.lines)}
    for comp, k in start.items():
        df = n.c[comp].static
        if len(df):  # an empty frame keeps no columns through netCDF: leave it as it is
            df["gs_row"] = k + np.arange(len(df))


def _first_snapshot(n, report: ImportReport) -> None:
    """Every time-varying input at the first snapshot, into the static frames; one snapshot, `now`, left."""
    sns = n.snapshots
    if len(sns) > 1:
        report.skip("snapshot", "only the first snapshot is read (single-period power flow and OPF)", len(sns) - 1,
                    example=str(sns[1]))
    if len(getattr(n, "investment_periods", [])):
        report.warn("investment periods are not read (multi-period planning is out of scope)", "invest")
    first = sns[0] if len(sns) else None
    moved: dict[str, int] = {}
    for c in n.components:
        if not len(c.static):
            continue
        d = c.defaults
        for attr, df in list(c.dynamic.items()):
            if not len(df.columns) or first is None or attr not in d.index or "Input" not in str(d.at[attr, "status"]):
                continue
            row = df.loc[first]
            cols = [k for k in df.columns if k in c.static.index]
            vals = pd.to_numeric(row[cols], errors="coerce") if len(cols) else row[cols]
            ok = [k for k in cols if pd.notna(vals[k])]
            if ok:
                c.static.loc[ok, attr] = vals[ok].to_numpy()
                moved[f"{c.list_name}.{attr}"] = len(ok)
    if moved:
        report.notes.append("Time-varying inputs at the first snapshot (" + str(first) + "): "
                            + ", ".join(f"{k} ({v})" for k, v in sorted(moved.items())) + ".")
    n.set_snapshots(["now"])
    for c in n.components:
        for attr in list(c.dynamic):
            c.dynamic[attr] = pd.DataFrame(index=n.snapshots)


def _drop_non_ac(n, report: ImportReport) -> set:
    """Remove buses whose carrier is not AC and every element on them, links aside (their ports there are dropped
    by `_links_to_injections`). Returns the removed buses."""
    carrier = n.buses["carrier"].fillna("").astype(str)
    gone = list(n.buses.index[~carrier.isin(AC)])
    if not gone:
        return set()
    _skip(report, "bus", "carrier not AC (a DC or energy-carrier bus): removed with the elements on it", gone)
    dead = set(gone)
    for c in n.components:
        if c.name in ("Bus", "Link") or not len(c.static):
            continue
        cols = [k for k in c.static.columns if k == "bus" or (k.startswith("bus") and k[3:].isdigit())]
        if not cols:
            continue
        hit = c.static.index[c.static[cols].isin(dead).any(axis=1)]
        if len(hit):
            _skip(report, c.name, "on a bus that is not AC", hit)
            n.remove(c.name, list(hit))
    n.remove("Bus", gone)
    return dead


def _links_to_injections(n, report: ImportReport, dead: set) -> None:
    L = n.links
    if not len(L):
        return
    ports = sorted((k for k in L.columns if k.startswith("bus") and k[3:].isdigit()), key=lambda k: int(k[3:]))
    names, buses, p = [], [], []
    for link, row in L.iterrows():
        if not bool(row.get("active", True)):
            continue
        p0 = float(row.get("p_set", np.nan))
        p0 = 0.0 if not np.isfinite(p0) else p0
        for k in ports:
            bus = row[k]
            if not isinstance(bus, str) or not bus or bus in dead:
                continue
            i = int(k[3:])
            eff = 1.0 if i == 0 else float(row.get("efficiency" if i == 1 else f"efficiency{i}", 1.0))
            names.append(f"{link}:{i}")
            buses.append(bus)
            p.append(p0 if i == 0 else -eff * p0)  # PyPSA: p_i = −efficiency_i · p0, a withdrawal like a load's
    _warn(report, "Links become fixed injections at their AC ports (loads <link>:<port> from p_set; 0 where none): the "
                "power flow does not dispatch them", "links", L.index)
    n.remove("Link", list(L.index))
    if names:
        taken = set(n.loads.index)
        clash = [x for x in names if x in taken]
        if clash:
            raise ValueError(f"load names {clash[:3]} are taken: rename them before import")
        n.add("Load", names, bus=buses, p_set=p, q_set=0.0)
        # whole columns, never NaN beside values: netCDF needs one type per column (the file must export again)
        _column(n.loads, "gs_link", "")
        n.loads.loc[names, "gs_link"] = [x.rsplit(":", 1)[0] for x in names]


def _storage_to_units(n, report: ImportReport) -> None:
    S = n.storage_units
    if not len(S):
        return
    taken = set(n.generators.index)
    names = [s if s not in taken else f"{s} (storage)" for s in S.index]
    p_set = pd.to_numeric(S["p_set"], errors="coerce").fillna(0.0).to_numpy(float)
    q_set = pd.to_numeric(S["q_set"], errors="coerce").fillna(0.0).to_numpy(float)
    n.add("Generator", names, bus=S["bus"].to_numpy(), p_nom=S["p_nom"].to_numpy(float),
          p_max_pu=S["p_max_pu"].to_numpy(float), p_min_pu=S["p_min_pu"].to_numpy(float), p_set=p_set, q_set=q_set,
          marginal_cost=S["marginal_cost"].to_numpy(float), carrier=S["carrier"].to_numpy(),
          control=S["control"].to_numpy(), active=S["active"].to_numpy(bool))
    _column(n.generators, "gs_storage", False)
    n.generators.loc[names, "gs_storage"] = True
    _warn(report, "Storage units become units with Pmin = p_min_pu·p_nom (−Pmax by default): no state of charge, no "
                "inflow", "storage", S.index)
    n.remove("StorageUnit", list(S.index))


def _skip_unsupported(n, report: ImportReport) -> None:
    for c in list(n.components):
        if c.name in KEPT or not len(c.static):
            continue
        reason = ("an optimisation constraint, not read" if c.name == "GlobalConstraint"
                  else "no counterpart in a single-period power flow")
        _skip(report, c.name, reason, c.static.index)
        n.remove(c.name, list(c.static.index))


def _branches(n, report: ImportReport, keep: bool = False) -> None:
    from pypsa.network.power_flow import apply_line_types, apply_transformer_types

    from ..pypsa_model.build import set_branch_rating

    for comp, apply in (("Line", apply_line_types), ("Transformer", apply_transformer_types)):
        df = n.c[comp].static
        if not len(df):
            continue
        typed = df["type"].fillna("").astype(str) != ""
        if typed.any():
            apply(n)
            df = n.c[comp].static
            _column(df, "gs_std_type", "")
            df.loc[typed, "gs_std_type"] = df.loc[typed, "type"]
            df.loc[typed, "type"] = ""
            report.notes.append(f"{int(typed.sum())} {comp.lower()}s use PyPSA standard types: their r, x and b come "
                                "from PyPSA's type table (the type name is kept in gs_std_type).")
        if comp == "Transformer":
            side1 = df.index[df["tap_side"].astype(int) == 1]
            if len(side1):  # the same transformer turned round: tap on the from side, the shift reversed
                b0 = df.loc[side1, "bus0"].copy()
                df.loc[side1, "bus0"] = df.loc[side1, "bus1"]
                df.loc[side1, "bus1"] = b0
                df.loc[side1, "phase_shift"] = 0.0 - df.loc[side1, "phase_shift"]  # never −0.0 (see `_negated`)
                df.loc[side1, "tap_side"] = 0
                _column(df, "gs_turned", False)
                df.loc[side1, "gs_turned"] = True
                _warn(report, "transformers with the tap on bus1 are turned round (bus0 ↔ bus1, the phase shift "
                            "reversed): their p0 is now the other end's", "tap-side", side1)
            t_model = df.index[df["model"].astype(str) == "t"]
            if len(t_model):
                lossy = [x for x in t_model if df.at[x, "b"] != 0 or df.at[x, "g"] != 0]
                df.loc[t_model, "model"] = "pi"
                if lossy:
                    _warn(report, "transformers with PyPSA's T model and a magnetising admittance are solved as π "
                                "(MATPOWER's model; the difference is of order |z·y|/4)", "t-model", lossy)
            unrated = df.index[~(df["s_nom"] > 0)]
            for x in unrated:  # PyPSA's per unit is on s_nom: a zero rating has no impedance base
                set_branch_rating(n, comp, x, 0.0)
            if len(unrated):
                _warn(report, "transformers without s_nom take the system base (100 MVA) for their per-unit "
                            "impedances and are unrated", "trafo-unrated", unrated)
        g = df.index[df["g"].fillna(0) != 0]
        if len(g):
            df.loc[g, "g"] = 0.0
            _warn(report, f"{comp.lower()} shunt conductance g is dropped (a MATPOWER branch has none)", f"g-{comp}", g)
        smax = df.index[(df["s_max_pu"] != 1.0) & (df["s_nom"] > 0) & ~df["s_nom_extendable"].astype(bool)]
        for x in smax:
            set_branch_rating(n, comp, x, float(df.at[x, "s_nom"] * df.at[x, "s_max_pu"]))
        if len(smax):
            df = n.c[comp].static
            df.loc[smax, "s_max_pu"] = 1.0
            report.notes.append(f"{len(smax)} {comp.lower()}s have s_max_pu ≠ 1: their rating is s_nom · s_max_pu.")
        ext = df["s_nom_extendable"].astype(bool)
        if ext.any() and not keep:  # Chat LMP writes an unrated branch as extendable: only a foreign one is news
            report.notes.append(f"{int(ext.sum())} {comp.lower()}s are extendable (capacity expansion): Chat LMP "
                                "treats them as unrated.")
        if comp == "Line":
            free = df.index[~(df["s_nom"] > 0) & ~ext]
            if len(free):
                _warn(report, "lines without s_nom are unrated (no limit in the OPF; PyPSA's own optimize would hold "
                              "them at zero flow)", "line-unrated", free)


def _circuits(n, report: ImportReport) -> None:
    """Circuit ids 1, 2, … per pair of buses for branches without one (ids already there are kept and skipped), so
    `<from>-<to>-<ckt>` references find each of several parallel branches."""
    used: dict[frozenset, set] = {}
    todo = []
    for comp in ("Line", "Transformer"):
        df = n.c[comp].static
        if not len(df):
            continue
        if "gs_ckt" not in df:
            df["gs_ckt"] = ""
        ck = df["gs_ckt"].where(df["gs_ckt"].notna(), "").astype(str).str.strip()
        df["gs_ckt"] = ck
        for name, b0, b1, c in zip(df.index, df["bus0"], df["bus1"], ck):
            pair = frozenset((b0, b1))
            if c:
                used.setdefault(pair, set()).add(c)
            else:
                todo.append((comp, name, pair))
    for comp, name, pair in todo:
        ids = used.setdefault(pair, set())
        k = 1
        while str(k) in ids:
            k += 1
        ids.add(str(k))
        n.c[comp].static.at[name, "gs_ckt"] = str(k)
    parallel = sum(1 for ids in used.values() if len(ids) > 1)
    if todo and parallel:
        report.notes.append(f"{parallel} bus pairs carry parallel branches: they are circuits 1, 2, … in order.")


def _units_and_loads(n, report: ImportReport) -> None:
    G = n.generators
    if len(G):
        neg = G.index[G["sign"] != 1]
        if len(neg):
            lo, hi = G.loc[neg, "p_min_pu"].copy(), G.loc[neg, "p_max_pu"].copy()
            mag = G.loc[neg, "sign"].abs()
            G.loc[neg, "p_max_pu"], G.loc[neg, "p_min_pu"] = _negated(lo * mag), _negated(hi * mag)
            for a in ("p_set", "q_set"):
                G.loc[neg, a] = _negated(G.loc[neg, a])
            G.loc[neg, "sign"] = 1.0
            _warn(report, "units with sign −1 are turned into ordinary units (p_set, q_set and the p_*_pu range "
                          "negated)", "gen-sign", neg)
        for a in ("p_set", "q_set"):
            G[a] = pd.to_numeric(G[a], errors="coerce").fillna(0.0)
        if (G["marginal_cost_quadratic"] != 0).any():
            G["gs_c2"] = G["marginal_cost_quadratic"].astype(float)
            G["marginal_cost_quadratic"] = 0.0
            report.notes.append("Quadratic costs move to gs_c2 (the OPF is a piecewise-linear LP, never a QP).")
        if G["committable"].astype(bool).any():
            _warn(report, "unit commitment is not read: committable units are dispatched continuously", "committable",
                  G.index[G["committable"].astype(bool)])
        if G["p_nom_extendable"].astype(bool).any():
            report.notes.append(f"{int(G['p_nom_extendable'].astype(bool).sum())} units are extendable (capacity "
                                "expansion): their Pmax is p_nom · p_max_pu as written.")
        bare = int(G["gs_qmax"].isna().sum()) if "gs_qmax" in G else len(G)
        if bare:
            report.notes.append(f"{bare} units carry no reactive limits (PyPSA has none): AC runs them at ±9,999 MVAr "
                                "(gs_qmax, gs_qmin).")
    Ld = n.loads
    if len(Ld):
        pos = Ld.index[Ld["sign"] != -1]
        if len(pos):
            for a in ("p_set", "q_set"):
                Ld.loc[pos, a] = _negated(Ld.loc[pos, a] * Ld.loc[pos, "sign"])
            Ld.loc[pos, "sign"] = -1.0
            _warn(report, "loads with sign +1 are turned into ordinary loads (p_set and q_set negated)", "load-sign",
                  pos)
        for a in ("p_set", "q_set"):
            Ld[a] = pd.to_numeric(Ld[a], errors="coerce").fillna(0.0)


def _buses(n, report: ImportReport) -> dict:
    """Bus numbers, names, areas and voltage limits; returns the area names."""
    B = n.buses
    names = [str(x) for x in B.index]
    have = pd.to_numeric(B["gs_number"], errors="coerce").to_numpy(float) if "gs_number" in B \
        else np.full(len(B), np.nan)
    numbers = np.where(np.isfinite(have), have, 0).astype(np.int64)
    taken = set(numbers[numbers > 0].tolist())
    for i in np.flatnonzero(numbers == 0):
        nm = names[i]
        if nm.isdigit() and int(nm) > 0 and int(nm) not in taken:
            numbers[i] = int(nm)
            taken.add(int(nm))
    nxt = max(taken, default=0) + 1
    renumbered = []
    for i in np.flatnonzero(numbers == 0):
        numbers[i] = nxt
        nxt += 1
        renumbered.append(i)
    B["gs_number"] = numbers
    B["gs_name"] = [x if isinstance(x, str) else nm for x, nm in zip(B["gs_name"], names)] if "gs_name" in B \
        else names
    if renumbered:
        report.notes.append(f"{len(renumbered)} buses have names that are not bus numbers: they are numbered from "
                            f"{int(numbers[renumbered[0]])} (the name stays the element's id).")
    areas = {1: "Area 1"}
    if "gs_area" in B:  # a Chat LMP network: its areas and zones stay, new buses go to area and zone 1
        if not B["gs_area"].isna().any():
            areas = {}
        B["gs_area"] = B["gs_area"].fillna(1).astype(np.int64)
        B["gs_zone"] = B["gs_zone"].fillna(1).astype(np.int64) if "gs_zone" in B else 1
    elif "country" in B.columns and B["country"].fillna("").astype(str).str.len().gt(0).any():
        keys = sorted(set(B["country"].fillna("").astype(str)) - {""})
        areas = {k + 1: v for k, v in enumerate(keys)}
        if (B["country"].fillna("") == "").any():
            areas[len(keys) + 1] = "Other"
        num = {v: k for k, v in areas.items()}
        B["gs_area"] = [num.get(str(c) or "Other", num.get("Other", 1)) for c in B["country"].fillna("")]
        report.notes.append(f"Areas from the buses' country: {', '.join(areas.values())}.")
        B["gs_zone"] = 1
    else:
        B["gs_area"] = 1
        B["gs_zone"] = 1
    bad = ~(B["v_nom"] > 0)
    if bad.any():
        B.loc[bad, "v_nom"] = 1.0
        B["gs_kv_unknown"] = bad.to_numpy() | (B["gs_kv_unknown"].fillna(False).astype(bool).to_numpy()
                                               if "gs_kv_unknown" in B else False)
        _warn(report, "buses without a nominal voltage are at v_nom = 1 kV", "kv", B.index[bad])
    lo, hi = B["v_mag_pu_min"].to_numpy(float), B["v_mag_pu_max"].to_numpy(float)
    unset = ~(lo > 0) & ~np.isfinite(hi)
    if unset.any():
        B.loc[unset, "v_mag_pu_min"] = VMIN
        B.loc[unset, "v_mag_pu_max"] = VMAX
        report.notes.append(f"{int(unset.sum())} buses have no voltage limits: {VMIN}-{VMAX} pu are used for "
                            "reporting AC voltages.")
    B.loc[~np.isfinite(B["v_mag_pu_max"]), "v_mag_pu_max"] = VMAX
    return areas


# ---- placement, costs and the report, on the finished network --------------------------------------------------------
def finish(n, kind: str, report: ImportReport) -> None:
    """A schematic layout where a foreign network has no coordinates, the studio cost table where it has no costs (as
    for every upload), and the format label and report in `n.meta["gs"]["meta"]`."""
    from ..pypsa_model import meta as M
    from ..pypsa_model.view import View

    gs = n.meta["gs"]
    meta = gs["meta"]
    native = "exported_from" in meta
    if native:
        _cost_new_units(n, gs, report)
    else:
        from ..model.costs import DEFAULT_COST_NOTICE, default_gencost
        from ..model.layout import schematic_layout
        from ..pypsa_model.build import cost_model_column, gencost_columns

        case = View(n).case
        if not gs["case"]["geo"]:
            lon, lat = schematic_layout(case)
            n.buses["x"], n.buses["y"] = lon, lat
            meta["placement"] = "schematic"
            report.notes.append("No coordinates in the network: schematic layout.")
        else:
            meta["placement"] = "file"
        G = n.generators
        default = default_gencost(case)
        has_costs = bool((G["marginal_cost"] != 0).any()) or ("gs_c2" in G and bool((G["gs_c2"] != 0).any()))
        if has_costs:
            col = cost_model_column("default")
            G[col] = [json.dumps(np.asarray(r, float).tolist()) for r in default]
            gs["cost_models"] = {"default": col, "case": ""}
            meta["costs"] = "case"
        else:
            cols = gencost_columns(default, len(G))
            for a in ("marginal_cost", "gs_c2", "gs_c0", "start_up_cost", "shut_down_cost"):
                G[a] = cols[a]
            gs["cost_models"] = {"default": ""}
            meta["costs"] = "default"
            meta["cost_notice"] = DEFAULT_COST_NOTICE
            report.notes.append("No generator costs in the network: the OPF uses default costs (see the OPF panel).")
    meta["source_label"] = FORMAT_LABEL[kind]
    meta["import_report"] = M.encode(report.as_dict())


FORMAT_LABEL = {"pypsa": "PyPSA netCDF", "pypsa-csv": "PyPSA CSV folder"}


def _cost_new_units(n, gs: dict, report: ImportReport) -> None:
    """A Chat LMP network's cost models for the units added to it in PyPSA. Each empty `gs_cost_<model>` cell (it
    would read back as a cost of zero, so the OPF would dispatch the unit first) takes the unit's own cost
    (`marginal_cost`, `gs_c2`, `gs_c0`), or the studio fuel table's where the unit has none; a unit added without a
    cost in the network's own columns takes the fuel table's there too. The report names them."""
    from ..model.costs import default_gencost
    from ..pypsa_model.build import gencost_columns
    from ..pypsa_model.view import View

    G = n.generators
    if not len(G):
        return
    models = {m: c for m, c in (gs.get("cost_models") or {}).items() if c is not None}

    def num(col: str) -> np.ndarray:
        return pd.to_numeric(G[col], errors="coerce").fillna(0.0).to_numpy(float) if col in G else np.zeros(len(G))

    empty = {m: (G[c].isna() | (G[c].astype(str).str.strip() == "")).to_numpy() if c in G else np.ones(len(G), bool)
             for m, c in models.items() if c}
    added = G["gs_row"].isna().to_numpy() if "gs_row" in G else np.zeros(len(G), bool)
    for e in empty.values():  # a unit with no row under another model was not there when it was exported
        added |= e
    free = added & (num("marginal_cost") == 0) & (num("gs_c2") == 0)
    if not free.any() and not any(e.any() for e in empty.values()):
        return
    studio = default_gencost(View(n).case)
    named: dict[str, list] = {}
    own_model = next((m for m, c in models.items() if c == ""), None)
    if free.any() and own_model is not None:
        cols = gencost_columns(studio[free], int(free.sum()))
        for a in ("marginal_cost", "gs_c2", "gs_c0", "start_up_cost", "shut_down_cost"):
            G.loc[free, a] = cols[a]
        named[own_model] = list(G.index[free])
    own = np.column_stack([np.full(len(G), 2.0), num("start_up_cost"), num("shut_down_cost"), np.full(len(G), 3.0),
                           num("gs_c2"), num("marginal_cost"), num("gs_c0")])
    for m, e in empty.items():
        if not e.any():
            continue
        col = models[m]
        if col not in G:
            G[col] = ""
        rows = [own[i] if (own[i, 4] or own[i, 5]) else studio[i] for i in np.flatnonzero(e)]
        G.loc[e, col] = [json.dumps(np.asarray(r, float).tolist()) for r in rows]
        named[m] = list(G.index[e])
    units = sorted({str(u) for us in named.values() for u in us})
    report.notes.append(f"{len(units)} units added since the export had no cost under "
                        + ", ".join(f"'{m}'" for m in sorted(named)) + ": they take their own marginal cost, or the "
                        "studio fuel table's where they have none (" + ", ".join(units[:EXAMPLES])
                        + (", …" if len(units) > EXAMPLES else "") + ").")


def import_network(kind: str, paths: list[Path], case_id: str, name: str, work: Path):
    """The upload's network and report: read, made readable by the view (foreign networks), placed and costed."""
    n, report = read_network(kind, paths, case_id, name, work)
    finish(n, kind, report)
    return n, report
