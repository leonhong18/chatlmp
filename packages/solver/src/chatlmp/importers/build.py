"""Assemble a case from uploaded files: detect each file's role, import the network, apply its companions
(contingencies, monitored set, subsystems, coordinates, costs) and place it on the map (`placement.py`: the model's
coordinates, a plug-in's placement, or a schematic layout).

Roles: RAW and the PSS/E companions by extension; the other formats by their content or their extension:
    network   one of: PSS/E RAW (.raw), CIM/CGMES (.xml/.rdf/.zip of profiles), MATPOWER (.m), PowerWorld AUX
              (.aux with Bus and Branch data), a PyPSA netCDF (.nc, with its .gs.json.gz sidecar) or a PyPSA CSV
              folder (its files, or a zip of them: `importers/pypsa_net.py`)
    con/mon/sub  PSS/E contingency, monitored-element and subsystem files
    aux       an AUX next to another network file: substation coordinates, fuels, costs
    costs     a CSV of generator costs (see model/costs.costs_from_csv)
Costs loaded later (Load costs…) are kept apart, in the upload's `costs/` folder, and passed in as `costs`: they are
only ever read as costs. A cost file that fails to parse is a warning, never a failed import.
Zips are expanded (flat, names sanitized; nested zips one level deep), once per upload and atomically (`built_dir`).
PyPSA networks are taken only as netCDF (`.nc` with netCDF's own magic) or CSV folders; PyPSA's HDF5 and Excel files
are refused before any reader sees them.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import zipfile
from pathlib import Path

import numpy as np

from ..model.case import Case
from ..model.costs import (
    DEFAULT_COST_NOTICE,
    costs_from_aux,
    costs_from_csv,
    costs_from_matpower,
    default_gencost,
)
from .report import ImportReport

NETWORK_ORDER = ("raw", "cgmes", "matpower", "aux", "pypsa", "pypsa-csv")
PYPSA_KINDS = ("pypsa", "pypsa-csv")
FORMAT_LABEL = {"raw": "PSS/E RAW", "cgmes": "CIM/CGMES", "matpower": "MATPOWER", "aux": "PowerWorld AUX",
                "pypsa": "PyPSA netCDF", "pypsa-csv": "PyPSA CSV folder"}
MAX_ZIP_BYTES = 4 << 30
MAX_ZIP_MEMBERS = 20_000  # files across the upload's zips: empty members cost nothing against the byte budget


def stamp(files: list[Path]) -> str:
    """A short key for a set of files (names, sizes and modification times): the folder built from them."""
    h = hashlib.sha256()
    for f in sorted(files, key=lambda p: p.name):
        st = f.stat()
        h.update(f"{f.name}\0{st.st_size}\0{st.st_mtime_ns}\0".encode())
    return h.hexdigest()[:16]


def built_dir(work: Path, key: str, fill) -> Path:
    """`work/key`, built once and only read afterwards: `fill(tmp)` writes it into a fresh temporary folder, which is
    then renamed into place in one step. Every process that loads an upload (the API, the CLI, each N-1 pool worker)
    asks for the same folder; one builds it, a process that loses the race to rename drops its own copy and reads the
    winner's, and nothing ever deletes a finished folder under a reader. A changed upload has new file times, so a new
    key (the import itself clears old folders: `api.uploads._import`)."""
    dest = work / key
    if dest.is_dir():
        return dest
    work.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".building-", dir=work))
    try:
        fill(tmp)
        try:
            os.rename(tmp, dest)
        except OSError:
            if not dest.is_dir():
                raise
            shutil.rmtree(tmp, ignore_errors=True)  # another process renamed its copy first
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return dest


def _size(b: int) -> str:
    return f"{b / 2**30:g} GB" if b >= 1 << 30 else f"{b / 2**20:g} MB"


def _unzip(z_path: Path, into: Path, nested: bool, budget: list[int]) -> None:
    """Extract a zip flat into `into` (names sanitized, repeats numbered), its own zips one level deep. `budget` is the
    whole upload's, [bytes, members]: every member, nested ones included, counts against one `MAX_ZIP_BYTES` and one
    `MAX_ZIP_MEMBERS`, and no member may be larger than an uploaded file may be (`cases.uploads.MAX_FILE_BYTES`). Sizes
    are the zip's declared ones, which `zipfile` holds each member to as it reads (a member that inflates past its
    header fails its CRC)."""
    from ..cases.uploads import MAX_FILE_BYTES, safe_name

    into.mkdir(parents=True, exist_ok=True)
    inner: list[Path] = []
    with zipfile.ZipFile(z_path) as z:
        for info in z.infolist():
            if info.is_dir():
                continue
            if info.file_size > MAX_FILE_BYTES:
                raise ValueError(f"{z_path.name}: {safe_name(info.filename)} expands to more than "
                                 f"{_size(MAX_FILE_BYTES)}, the limit for one file")
            budget[0] += info.file_size
            budget[1] += 1
            if budget[1] > MAX_ZIP_MEMBERS:
                raise ValueError(f"{z_path.name}: the upload's zips hold more than {MAX_ZIP_MEMBERS} files")
            if budget[0] > MAX_ZIP_BYTES:
                raise ValueError(f"{z_path.name}: the upload's zips expand to more than {_size(MAX_ZIP_BYTES)}")
            dest = into / safe_name(info.filename)
            k = 1
            while dest.exists():
                dest = into / f"{k}-{safe_name(info.filename)}"
                k += 1
            with z.open(info) as src, open(dest, "wb") as dst:
                shutil.copyfileobj(src, dst)
            if nested and zipfile.is_zipfile(dest):
                inner.append(dest)
    for k, zz in enumerate(inner):  # "#" is never in a sanitized member name, so no member can take this folder's
        _unzip(zz, into / f"zip#{k}", nested=False, budget=budget)
        zz.unlink()


def expand(files: list[Path], work: Path) -> list[Path]:
    """Expand zips (flat; nested zips one level) into a folder under `work` built once per set of zips
    (`built_dir`); other files pass through. The expanded files come back in a stable order."""
    from .pypsa_net import REFUSED

    # an .xlsx is a zip too: it stays whole, so classify refuses it by name with its message
    zips = [f for f in files if f.suffix.lower() not in REFUSED and zipfile.is_zipfile(f)]
    if not zips:
        return list(files)

    def fill(tmp: Path) -> None:
        budget = [0, 0]
        for k, f in enumerate(zips):
            _unzip(f, tmp / str(k), nested=True, budget=budget)

    root = built_dir(work, "x-" + stamp(zips), fill)
    out: list[Path] = []
    for f in files:
        if f in zips:
            sub = root / str(zips.index(f))
            out += sorted((p for p in sub.rglob("*") if p.is_file()), key=lambda p: p.relative_to(sub).as_posix())
        else:
            out.append(f)
    return out


def _head(p: Path, n: int = 65536) -> bytes:
    with open(p, "rb") as fh:
        return fh.read(n)


def classify(files: list[Path]) -> dict[str, list[Path]]:
    """Role → files. Unknown files are listed under "unknown"."""
    from .pypsa_net import csv_network_files, is_netcdf, is_sidecar, refusal

    roles: dict[str, list[Path]] = {}
    pypsa_csv = set(csv_network_files(files))
    for p in files:
        ext = p.suffix.lower()
        head = _head(p)
        text = head.decode("latin-1", "replace")
        low = text.lower()
        if p in pypsa_csv:
            role = "pypsa-csv"
        elif refusal(p, head) is not None:
            role = "refused"
        elif is_sidecar(p):
            role = "pypsa-sidecar"
        elif is_netcdf(p, head):
            role = "pypsa"
        elif ext in (".xml", ".rdf") or (b"<rdf:RDF" in head or b"rdf:RDF" in head[:4096]):
            role = "cgmes" if ("cim" in low and "rdf" in low) else "unknown"
        elif ext == ".raw":
            role = "raw"
        elif ext == ".con":
            role = "con"
        elif ext == ".mon":
            role = "mon"
        elif ext == ".sub":
            role = "sub"
        elif ext == ".m" or "function mpc" in low:
            role = "matpower"
        elif ext == ".aux" or "data (" in low:
            role = "aux"
        elif ext in (".csv", ".txt") and ("c1" in low.split("\n", 1)[0] or "cost" in low.split("\n", 1)[0]):
            role = "costs"
        else:
            role = "unknown"
        roles.setdefault(role, []).append(p)
    return roles


def _aux_has_network(p: Path) -> bool:
    with open(p, "rb") as fh:
        data = fh.read()
    return b"DATA (Branch" in data and b"DATA (Bus" in data


def build_case(case_id: str, title: str, files: list[Path], work: Path,
               costs: Path | None = None) -> tuple[Case, ImportReport]:
    case, report, _ = build_upload(case_id, title, files, work, costs)
    return case, report


def build_upload(case_id: str, title: str, files: list[Path], work: Path, costs: Path | None = None):
    """(case, report, network): the network is the PyPSA network a PyPSA upload opens as (the case is its array
    view), None for the other formats, whose case the builder turns into one. `costs` is a cost file loaded later
    (Load costs…): it becomes the `uploaded` cost model, over any the files carry."""
    files = expand(files, work)
    roles = classify(files)
    auxes = roles.get("aux", [])
    net = None
    for kind in NETWORK_ORDER:
        if kind == "aux":
            whole = [p for p in auxes if _aux_has_network(p)]
            if whole:
                net = ("aux", whole[:1])
                auxes = [p for p in auxes if p not in whole[:1]]
                break
        elif roles.get(kind):
            net = (kind, roles[kind])
            break
    if net is None:
        if roles.get("refused"):
            from .pypsa_net import refusal

            raise ValueError("; ".join(f"{p.name}: {refusal(p, _head(p))}" for p in roles["refused"]))
        raise ValueError("no network model found: upload a PSS/E .raw, CIM/CGMES XML (or a zip of them), a MATPOWER "
                         ".m, a whole-case PowerWorld .aux, a PyPSA netCDF (.nc) or a PyPSA CSV folder's files")
    kind, paths = net
    if kind in PYPSA_KINDS:
        if costs is not None:
            roles = {**roles, "costs-loaded": [costs]}
        return _pypsa_upload(kind, paths, roles, case_id, title, work)
    if kind in ("raw", "matpower") and len(paths) > 1:
        raise ValueError(f"more than one {FORMAT_LABEL[kind]} file: {', '.join(p.name for p in paths)}")
    try:
        case, report = _read_network(kind, paths, case_id, title)
        if case.nb == 0 or case.nl == 0:
            raise ValueError("no buses or no branches were read")
    except Exception as e:
        names = ", ".join(p.name for p in paths)
        raise ValueError(f"{names} could not be read as {FORMAT_LABEL[kind]}: {e}") from e
    report.files = [Path(f).name for f in report.files] or [p.name for p in paths]
    case.meta["source_label"] = FORMAT_LABEL[kind]
    text = carried_notice(kind, paths, case)
    if text:  # the notice of the case it was exported from: it travels with the model (cases/__init__.py)
        case.meta["notice"] = text
        report.notes.append("The file carries a case notice (as `cases export` writes one): the upload carries it on "
                            "every result.")
    for other in ("raw", "cgmes"):
        for p in roles.get(other, []) if other != kind else ():
            report.warn(f"a {FORMAT_LABEL[other]} model next to the {FORMAT_LABEL[kind]} one was not read: the "
                        f"case is {', '.join(q.name for q in paths[:3])}", "other-network", p.name)
    for p in roles.get("unknown", []):
        report.skip("file", "not a recognised format", example=p.name)
    for role in ("pypsa", "pypsa-csv", "pypsa-sidecar"):
        for p in roles.get(role, []):
            report.skip("file", f"a PyPSA file next to a {FORMAT_LABEL[kind]} model: not read", example=p.name)
    if roles.get("refused"):
        from .pypsa_net import refusal

        for p in roles["refused"]:
            report.skip("file", refusal(p, _head(p)), example=p.name)

    for p in auxes:
        from .aux_case import apply_companion

        try:
            apply_companion(p, case, report)
        except Exception as e:  # a companion never sinks the import
            report.warn(f"AUX companion {p.name} could not be read: {e}", f"aux-fail-{p.name}")
    _contingencies(case, roles, report)
    _costs(case, roles, auxes, kind, paths, report, costs)
    from .placement import place

    place(case, report)
    case.meta["import_report"] = report.as_dict()
    return case, report, None


def _pypsa_upload(kind: str, paths: list[Path], roles: dict, case_id: str, title: str, work: Path):
    """A PyPSA network as the upload's case (`importers/pypsa_net.py`). Companion files are not applied to it."""
    from ..pypsa_model.view import View
    from .pypsa_net import import_network

    sidecars = roles.get("pypsa-sidecar", [])
    try:
        n, report = import_network(kind, paths + (sidecars if kind == "pypsa" else []), case_id, title, work)
        case = View(n).case
    except Exception as e:
        names = ", ".join(p.name for p in paths[:4])
        raise ValueError(f"{names} could not be read as {FORMAT_LABEL[kind]}: {e}") from e
    from .pypsa_net import refusal

    for role, ps in roles.items():
        if role in (kind, "pypsa-sidecar"):
            continue
        for p in ps:
            why = {"unknown": "not a recognised format", "refused": None}.get(
                role, "not applied to a PyPSA network (companions are for RAW, CGMES, MATPOWER and AUX models)")
            report.skip("file", why or refusal(p, _head(p)), example=p.name)
    from ..pypsa_model import meta as M

    text = case.meta.get("notice") or _notice_text(n.meta.get("notice") if isinstance(n.meta, dict) else None)
    if text:  # `cases export --to pypsa` writes it as the network's `meta["notice"]`
        case.meta["notice"] = text
    n.meta["gs"]["meta"]["import_report"] = M.encode(report.as_dict())
    case.meta["import_report"] = report.as_dict()
    return case, report, n


NOTICE_MAX = 4000  # characters: a notice is a paragraph, never a document


def _notice_text(value) -> str | None:
    """A notice as one paragraph, or None: blank, not text, or too long to be one."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text if 0 < len(text) <= NOTICE_MAX else None


def carried_notice(kind: str, paths: list[Path], case: Case) -> str | None:
    """The case notice a RAW or MATPOWER file carries where `cases export` writes it (agent/commands/discovery.py,
    NOTICE_KEPT), whole: a RAW file's heading line starting "Notice: " (the RAW reader keeps both heading lines as
    `meta["titles"]`), or a MATPOWER file's comment lines from one starting "% Notice: " at its head through the last
    comment line after it. None for a file with none, and for the other formats (a PyPSA netCDF carries it in its
    metadata, read by `_pypsa_upload`)."""
    if kind == "raw":
        for t in case.meta.get("titles") or []:
            if isinstance(t, str) and t.strip().startswith("Notice: "):
                return _notice_text(t.strip()[len("Notice: "):])
        return None
    if kind != "matpower" or not paths:
        return None
    try:
        lines = paths[0].read_text(errors="replace").splitlines()
    except OSError:
        return None
    for i, line in enumerate(lines[:12]):  # the head: the function line, the attribution, then the notice
        body = line.strip().lstrip("%").strip()
        if line.strip().startswith("%") and body.startswith("Notice: "):
            parts = [body[len("Notice: "):]]
            for more in lines[i + 1:]:
                if not more.strip().startswith("%"):
                    break
                parts.append(more.strip().lstrip("%").strip())
            return _notice_text(" ".join(parts))
    return None


def _read_network(kind: str, paths: list[Path], case_id: str, title: str) -> tuple[Case, ImportReport]:
    if kind == "raw":
        from .psse import read_raw

        case, report = read_raw(paths[0], case_id=case_id, name=title or paths[0].stem)
    elif kind == "cgmes":
        from .cgmes import read_cgmes

        case, report = read_cgmes(paths, case_id=case_id, name=title or paths[0].stem)
    elif kind == "matpower":
        from ..model.matpower import parse_matpower

        mpc = parse_matpower(paths[0])
        gc = mpc.get("gencost")
        case = Case(id=case_id, name=title or mpc["name"], base_mva=float(mpc["baseMVA"]), bus=mpc["bus"],
                    gen=mpc["gen"], branch=mpc["branch"], gencost=None if gc is None else gc[: mpc["gen"].shape[0]],
                    bus_names=list(mpc.get("bus_name") or []), meta={"source_format": "matpower"})
        report = ImportReport("matpower", files=[paths[0].name])
        report.counts.update({"buses": case.nb, "generators": case.ng, "branches": case.nl})
        report.notes.append("Transformers are classified from terminal kV, taps and phase shifts (MATPOWER has no "
                            "transformer list).")
        _matpower_bus_types(case, report)
        _matpower_dclines(case, mpc.get("dcline"), report)
    else:
        from .aux_case import read_aux_case

        case, report = read_aux_case(paths[0], case_id=case_id, name=title or paths[0].stem)
    case.id = case_id
    case.name = title or case.name
    if not case.area_names:
        case.area_names = {int(a): f"Area {int(a)}" for a in np.unique(case.bus[:, 6])}
    if not case.zone_names:
        case.zone_names = {int(z): f"Zone {int(z)}" for z in np.unique(case.bus[:, 10])}
    return case, report


def _matpower_bus_types(case: Case, report: ImportReport) -> None:
    """A BUS_TYPE outside 1 to 4 (PowerModels' `case5.m` has a 0; MATPOWER refuses it) is read as PQ (1), which is
    what the engine made of it anyway: never the reference, never voltage-controlled, so units there hold fixed P/Q."""
    from ..model.case import BUS_I, BUS_TYPE, PQ

    t = case.bus[:, BUS_TYPE]
    for k in np.flatnonzero(~np.isin(t, (1, 2, 3, 4))):
        report.warn("bus type outside 1 to 4 read as a PQ bus (type 1): it is never the reference and does not "
                    "control voltage, so generators there hold fixed P and Q", key="bus-type",
                    example=f"bus {int(case.bus[k, BUS_I])}: type {t[k]:g}")
        case.bus[k, BUS_TYPE] = PQ


def _matpower_dclines(case: Case, dc: np.ndarray | None, report: ImportReport) -> None:
    """`mpc.dcline` as the RAW importer's two-terminal DC lines: fixed P injections, PF drawn at the from bus (a load)
    and PT injected at the to bus (a negative load), so they persist in the bus loads through every build. Columns
    (MATPOWER `idx_dcline`): F_BUS T_BUS BR_STATUS PF PT QF QT VF VT PMIN PMAX QMINF QMAXF QMINT QMAXT LOSS0 LOSS1.
    PT is the file's, as MATPOWER's power flow takes it (its LOSS0/LOSS1 only bind PT to PF in an OPF)."""
    from ..model.case import BUS_I, PD

    if dc is None or dc.size == 0:
        return
    dc = np.atleast_2d(dc)
    has_pt = dc.shape[1] >= 5
    row = {int(b): k for k, b in enumerate(case.bus[:, BUS_I])}
    for k, d in enumerate(dc):
        d = np.concatenate([d, np.zeros(max(0, 5 - len(d)))])
        f, t, pf = int(d[0]), int(d[1]), float(d[3])
        ex = f"dcline row {k + 1}: {f}->{t}"
        report.count("dcline")
        if f not in row or t not in row:
            report.skip("dcline", "refers to a bus that is not in the bus data", example=ex)
            continue
        if d[2] <= 0:
            report.skip("dcline", "out of service (BR_STATUS=0)", example=ex)
            continue
        pt = float(d[4]) if has_pt else pf  # no PT column: no LOSS columns either, so lossless
        case.bus[row[f], PD] += pf
        case.bus[row[t], PD] -= pt
        report.warn("DC line modelled as fixed P injections (PF drawn at the from bus, PT injected at the to bus); "
                    "converter reactive power, voltage set points and limits are not modelled", key="dcline",
                    example=ex)


def _contingencies(case: Case, roles: dict, report: ImportReport) -> None:
    """Resolve .con/.mon/.sub against the case into the engine's contingency list and monitored set."""
    if not any(roles.get(k) for k in ("con", "mon", "sub")):
        return
    from ..engine.contingency import Contingency, Monitor
    from .psse import decode
    from .psse_aux import load_aux

    def text(k):
        ps = roles.get(k) or []
        if len(ps) > 1:
            report.warn(f"several .{k} files: using {ps[0].name}", f"many-{k}")
        return decode(ps[0].read_bytes()) if ps else None

    out = load_aux(case, con_text=text("con"), mon_text=text("mon"), sub_text=text("sub"))
    report.merge(out["report"])
    ctgs = [Contingency(c.name, tuple(int(b) for b in c.branches), tuple(int(g) for g in c.gens), tuple(c.other))
            for c in out["contingencies"] if c.branches or c.gens]
    if ctgs:
        case.meta["contingencies"] = ctgs
        case.meta["contingency_source"] = roles["con"][0].name
    mon = out.get("monitor")
    if mon is not None and roles.get("mon"):
        case.meta["monitor"] = Monitor(np.asarray(mon.branches, bool), np.asarray(mon.buses, bool),
                                       np.asarray(mon.vmin, float), np.asarray(mon.vmax, float),
                                       [{"name": i["name"], "branches": np.asarray(i["branches"], int),
                                         "weights": np.asarray(i["weights"], float), "rating": i.get("rating"),
                                         "missing": list(i.get("missing") or [])}
                                        for i in mon.interfaces])
        case.meta["monitor_source"] = roles["mon"][0].name
    if out.get("subsystems"):
        case.meta["subsystems"] = {s["name"]: s["buses"] for s in out["subsystems"]}
    dropped = [c.name for c in out["contingencies"] if not (c.branches or c.gens)]
    if dropped:
        report.warn(f"{len(dropped)} contingencies left nothing to simulate (unsupported actions only) and were "
                    "dropped", "ctg-empty", ", ".join(dropped[:3]))


def read_costs(path: Path, case: Case, base: np.ndarray, report: ImportReport) -> np.ndarray:
    """A cost file by its extension: a MATPOWER `.m`, a PowerWorld `.aux`, else a CSV (`model/costs.py`)."""
    ext = path.suffix.lower()
    if ext == ".m":
        return costs_from_matpower(path, case, base, report)
    if ext == ".aux":
        return costs_from_aux(path, case, base, report)
    return costs_from_csv(path.read_text(errors="replace"), case, base, report)


def _costs(case: Case, roles: dict, auxes: list[Path], kind: str, paths: list[Path], report: ImportReport,
           later: Path | None = None) -> None:
    """Cost models: the file's own (MATPOWER, AUX), uploaded ones (CSV, a companion .m/.aux, then a file loaded
    later, which wins), and the default. A cost file that cannot be read is a warning: it never sinks the import."""
    models = {"default": default_gencost(case)}
    if case.gencost is not None and len(case.gencost) == case.ng:
        models["case"] = case.gencost
    if kind == "aux":
        own = ImportReport("aux")
        try:
            models["case"] = costs_from_aux(paths[0], case, models["default"], own)
        except ValueError:
            pass
        # what its own Gen costs could not say (a field that is not a number, cubic terms), in the upload's report
        report.warnings += [{**w, "key": f"aux-costs:{w['key']}", "examples": list(w["examples"])} for w in own.warnings]
    sub = ImportReport("costs")
    loaded = None
    companions = [*roles.get("costs", []), *auxes, *(roles.get("matpower", []) if kind != "matpower" else [])]
    for p in companions:
        try:
            loaded = read_costs(p, case, models["default"] if loaded is None else loaded, sub)
        except Exception as e:  # noqa: BLE001 - a companion never sinks the import
            if p.suffix.lower() != ".aux":  # an AUX companion without Gen costs carries other things: no warning
                report.warn(f"cost file {p.name} could not be read: {e}", f"costs-fail-{p.name}")
    if later is not None:
        try:
            loaded = read_costs(later, case, models["default"], sub)
        except Exception as e:  # noqa: BLE001
            report.warn(f"cost file {later.name} could not be read: {e}", f"costs-fail-{later.name}")
    if loaded is not None:
        models["uploaded"] = loaded
        report.merge(sub)
    choice = "uploaded" if "uploaded" in models else ("case" if "case" in models else "default")
    case.meta["cost_models"] = models
    case.meta["costs"] = choice
    case.gencost = models[choice]
    if choice == "default":
        case.meta["cost_notice"] = DEFAULT_COST_NOTICE
        report.notes.append("No generator costs in the upload: the OPF uses default costs (see the OPF panel).")


# ---- importing an upload ("Open case…", `cases import`) -------------------------------------------------------------
def import_upload(uid: str, close_sessions=None) -> dict:
    """Build the case from a snapshot of the upload's files (`U.snapshot`, which every later load reads), then swap
    it in: the case's open sessions close (`close_sessions(case_id)`: the API's, which hold it) and a new import stamp
    tells every process still holding the old case (N-1 pool workers) to load it again (`cases.load_case`). A build
    that fails swaps nothing: the open sessions keep their case, and the upload lists as unavailable with the reason
    until an import succeeds. The API's route (`api/uploads.py`) and the agent's `cases import` both call it."""
    import secrets
    import time

    from ..cases import adopt, forget
    from ..cases import uploads as U

    meta = U.read_meta(uid)
    if not U.files(uid):
        raise ValueError("no files in this upload")
    case_id = U.PREFIX + uid
    stamp = secrets.token_hex(8)
    built_from = U.snapshot(uid, stamp)  # what this import builds, and every later load reads
    # folders built from earlier files go once this build is done (loads only ever add one, atomically)
    work = U.upload_path(uid) / "work"
    old = work.with_name(f"work-old-{secrets.token_hex(4)}")
    if work.is_dir():
        work.rename(old)
    t0 = time.perf_counter()
    try:
        case = U.UploadProvider(uid).load(built_from)
    except Exception as e:
        shutil.rmtree(work, ignore_errors=True)  # nothing expanded is left behind
        shutil.rmtree(old, ignore_errors=True)
        shutil.rmtree(U.upload_path(uid) / "imported" / stamp, ignore_errors=True)
        if meta.get("imported") or meta.get("import_error"):
            meta.update({"imported": False, "import_error": local_text(f"{type(e).__name__}: {e}", uid)})
            U.write_meta(uid, meta)
            forget(case_id)
        raise
    shutil.rmtree(old, ignore_errors=True)
    ms = (time.perf_counter() - t0) * 1e3
    # the timing is this import's, not the model's: it stays out of the case, whose fingerprint every process that
    # loads the upload must agree on
    report = {**case.meta["import_report"], "ms": round(ms, 1)}
    U.write_report(uid, report)
    if not meta.get("title"):
        meta["title"] = case.name
    meta.pop("import_error", None)
    meta.update({"imported": True, "format": report["format"], "case_id": case_id, "stamp": stamp,
                 "format_label": case.meta.get("source_label"), "summary": case.summary(),
                 "notice": case.meta.get("notice")})  # the file's notice, or None: the lists show it unloaded
    case.meta["upload"]["stamp"] = meta["stamp"]
    U.write_meta(uid, meta)
    U.drop_snapshots(uid, keep=stamp)
    forget(case_id)
    if close_sessions is not None:
        close_sessions(case_id)
    prov = U.UploadProvider(uid)
    case.name = prov.title
    adopt(prov, case)
    return {"case": {"id": case_id, "title": prov.title, **case.summary()}, "report": report}


def local_text(text: str, uid: str) -> str:
    """An error with this machine's folders taken out: the upload's own as `uploads/<id>`, the data folder's as
    `$CHATLMP_DATA` (a reply can reach a remote model provider through an agent)."""
    from ..cases import uploads as U
    from ..config import DATA

    for root, name in ((U.upload_path(uid), f"uploads/{uid}"), (DATA, "$CHATLMP_DATA")):
        for form in sorted({str(root), str(Path(root).resolve())}, key=len, reverse=True):  # /private/var/… first
            text = text.replace(form, name)
    return text
