"""Uploaded network models: "Open case…" in the UI.

Each upload lives in `$CHATLMP_DATA/uploads/<uid>/` (never in git, never sent anywhere): the original files
under `files/`, the files the last import built from under `imported/<stamp>/` (hard links), generator costs loaded
later under `costs/` (never read as a network model), `upload.json` (title, files, when, the import's stamp) and,
once imported, `report.json`. Its case id is `upload-<uid>` and it loads like any other case: the provider re-imports
the last import's files (`importers.build.build_case`), so a worker process that never saw the upload can still load
it by id, and a file added to or removed from `files/` since changes the model only at the next import. A PyPSA
upload (netCDF or CSV folder) is its own `pypsa.Network`: the provider's `network()` hands that Network to the
case registry instead of rebuilding one from the arrays (docs/import.md).

Uploaded models may be confidential (a licensed ERCOT SSWG case, for instance): they stay on this machine.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import unicodedata
import secrets
import shutil
import time
from pathlib import Path

from ..config import DATA
from ..model.case import Case

UPLOADS = DATA / "uploads"
PREFIX = "upload-"
MAX_FILE_BYTES = 2 << 30  # per uploaded file, and per zip member once expanded
_UID = re.compile(r"^[a-z0-9]{6,32}$")


def uploads_dir() -> Path:
    return UPLOADS


NAME_BYTES = 200  # a stored name's UTF-8 length: file systems allow 255 bytes, and a zip's repeat adds "<k>-"


def safe_name(name: str) -> str:
    """A flat, harmless file name: no directories, no leading dots, letters and digits of any script kept, a bounded
    length (a long name is cut before its extension, which says what the file is). A name that had to change (a
    character replaced or dropped, a cut) carries a short hash of the original, so two different names never share a
    stored name and the second never silently replaces the first; the same name sent again still replaces itself."""
    base = unicodedata.normalize("NFC", re.split(r"[\\/]", name)[-1].strip())
    clean = re.sub(r"[^\w. ()+-]", "_", base).lstrip(".") or "file"
    if clean == base and len(clean) <= 120 and len(clean.encode()) <= NAME_BYTES:
        return clean
    tag = "-" + hashlib.sha256(base.encode("utf-8", "surrogatepass")).hexdigest()[:8]
    stem, ext = (clean[: -len(Path(clean).suffix)], Path(clean).suffix[:16]) if Path(clean).suffix else (clean, "")
    stem = stem[: 120 - len(ext) - len(tag)]
    while len((stem + tag + ext).encode()) > NAME_BYTES:  # a file system counts bytes: CJK letters are three each
        stem = stem[:-1]
    return stem + tag + ext


def upload_path(uid: str) -> Path:
    if not _UID.match(uid):
        raise KeyError(f"bad upload id {uid!r}")
    return UPLOADS / uid


def create(title: str | None = None) -> str:
    uid = secrets.token_hex(5)
    d = UPLOADS / uid
    (d / "files").mkdir(parents=True)
    write_meta(uid, {"id": uid, "case_id": PREFIX + uid, "title": (title or "").strip()[:80], "created": time.time(),
                     "files": [], "imported": False})
    return uid


def read_meta(uid: str) -> dict:
    p = upload_path(uid) / "upload.json"
    if not p.is_file():
        raise KeyError(f"no upload {uid!r}")
    return json.loads(p.read_text())


def write_meta(uid: str, meta: dict) -> None:
    p = upload_path(uid) / "upload.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(meta, indent=1))
    tmp.replace(p)


def files(uid: str) -> list[Path]:
    d = upload_path(uid) / "files"
    return sorted(p for p in d.iterdir() if p.is_file()) if d.is_dir() else []


def too_large(name: str) -> str:
    return f"{name}: larger than {MAX_FILE_BYTES >> 20} MB"


def write_file(dest: Path, chunks, name: str | None = None) -> Path:
    """Write `chunks` (an iterable of bytes) to `dest`, refusing past `MAX_FILE_BYTES` as they arrive (nothing is left
    behind). `name` is the file's name in the message, when `dest` is a temporary one."""
    n = 0
    try:
        with open(dest, "wb") as fh:
            for c in chunks:
                n += len(c)
                if n > MAX_FILE_BYTES:
                    raise ValueError(too_large(name or dest.name))
                fh.write(c)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return dest


def part_path(uid: str) -> Path:
    """A temporary name inside the upload for a file still arriving (outside `files/`, so no import reads it)."""
    return upload_path(uid) / f".part-{secrets.token_hex(6)}"


def keep_file(uid: str, name: str, src: Path) -> Path:
    """Move a complete file into the upload's `files/` as `name`, replacing any file of that name in one step."""
    dest = upload_path(uid) / "files" / safe_name(name)
    os.replace(src, dest)
    meta = read_meta(uid)
    meta["files"] = [p.name for p in files(uid)]  # the directory's own names: on macOS `A.con` is `a.con`
    write_meta(uid, meta)
    return dest


def snapshot(uid: str, stamp: str) -> list[Path]:
    """The upload's files as an import builds from them: hard links (copies where a link fails) in
    `imported/<stamp>/`, which no later PUT or DELETE on `files/` changes."""
    dest = upload_path(uid) / "imported" / stamp
    dest.mkdir(parents=True)
    for p in files(uid):
        try:
            os.link(p, dest / p.name)
        except OSError:
            shutil.copy2(p, dest / p.name)
    return sorted(p for p in dest.iterdir() if p.is_file())


def drop_snapshots(uid: str, keep: str | None = None) -> None:
    """Remove the snapshots of earlier imports (all but `keep`)."""
    d = upload_path(uid) / "imported"
    for p in d.iterdir() if d.is_dir() else ():
        if p.name != keep:
            shutil.rmtree(p, ignore_errors=True)


def remove_file(uid: str, name: str) -> list[str]:
    """Remove one file from the upload (the one that made an import fail, say); the upload's files that remain. The
    model changes at the next import."""
    read_meta(uid)  # an upload that does not exist says so, not that it lacks the file
    held = {p.name: p for p in files(uid)}  # exact names: on a case-insensitive disk `A.con` would open `a.con`
    if name not in held:
        raise KeyError(f"no file {name!r} in upload {uid!r}")
    held[name].unlink()
    meta = read_meta(uid)
    meta["files"] = [p.name for p in files(uid)]
    write_meta(uid, meta)
    return meta["files"]


def add_file(uid: str, name: str, chunks) -> Path:
    """Write one file into the upload (`chunks`: an iterable of bytes), whole or not at all: a file refused part way
    leaves any earlier file of its name in place. Zips are expanded later, at import."""
    return keep_file(uid, name, write_file(part_path(uid), chunks, safe_name(name)))


def cost_file(uid: str) -> Path | None:
    """The generator costs last loaded into the upload's case (Load costs…), if any."""
    d = upload_path(uid) / "costs"
    found = sorted(p for p in d.iterdir() if p.is_file()) if d.is_dir() else []
    return found[-1] if found else None


def keep_costs(uid: str, src: Path) -> Path:
    """Keep a cost file that has parsed against the case: it replaces any earlier one, in its own folder, so it is
    only ever read as costs (a `.m` cost file next to a MATPOWER model is not a second model)."""
    d = upload_path(uid) / "costs"
    d.mkdir(exist_ok=True)
    for old in d.iterdir():
        old.unlink()
    return Path(shutil.move(str(src), str(d / safe_name(src.name))))


def delete(uid: str) -> None:
    d = upload_path(uid)
    if not d.is_dir():
        raise KeyError(f"no upload {uid!r}")
    shutil.rmtree(d)


def list_uploads() -> list[dict]:
    if not UPLOADS.is_dir():
        return []
    out = []
    for d in sorted(UPLOADS.iterdir()):
        if d.is_dir() and _UID.match(d.name) and (d / "upload.json").is_file():
            try:
                out.append(json.loads((d / "upload.json").read_text()))
            except (OSError, json.JSONDecodeError):
                continue
    return sorted(out, key=lambda m: -m.get("created", 0))


def read_report(uid: str) -> dict | None:
    """The last import's report, or None: none yet, or one that does not read (it is written whole, `write_report`,
    but one torn by a crash under an earlier version must not fail every listing)."""
    p = upload_path(uid) / "report.json"
    try:
        doc = json.loads(p.read_text()) if p.is_file() else None
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def write_report(uid: str, report: dict) -> None:
    """The import report, written whole (a temp file renamed into place), so a crash never leaves half of it."""
    from ..base.store import atomic_write

    atomic_write(upload_path(uid) / "report.json", json.dumps(report, indent=1, default=str))


class UploadProvider:
    """A case provider over one upload directory."""

    def __init__(self, uid: str):
        self.uid = uid
        self.id = PREFIX + uid
        meta = read_meta(uid)
        self.title = meta.get("title") or meta.get("name") or f"Upload {uid}"
        fmt = meta.get("format_label") or "uploaded model"
        self.description = (f"Uploaded {fmt} ({', '.join(meta.get('files', [])[:4])}). Stays on this machine, under "
                            f"{UPLOADS}.")
        self.uploaded = True
        if "notice" in meta:  # the notice the model's file carried (`importers.build.carried_notice`), or None:
            self.notice = meta["notice"]  # declared, so the lists show it without loading the case
        # an upload imported before its notice was recorded declares nothing: `cases.notice` loads it and reads the
        # notice its file carries

    def available(self) -> tuple[bool, str]:
        d = upload_path(self.uid)
        if not d.is_dir():
            return False, "deleted"
        meta = read_meta(self.uid)
        if meta.get("import_error"):
            return False, f"import failed: {meta['import_error']}"
        if not meta.get("imported"):
            return False, "not imported yet"
        return True, ""

    def sources(self) -> list[Path]:
        """The kept cost file (Load costs…), which every load reads as the upload's own costs: a process holding the
        case loaded before it changed loads it again (`cases._fresh`), as one that never loaded it would."""
        d = upload_path(self.uid) / "costs"
        return [d, *(sorted(p for p in d.iterdir() if p.is_file()) if d.is_dir() else [])]

    def stamp(self) -> str | None:
        """The upload's import stamp: a process holding a case loaded under another stamp holds an older import."""
        return read_meta(self.uid).get("stamp")

    def imported_files(self, meta: dict) -> list[Path]:
        """The files the last import built from (its snapshot), so every process loads that model under its stamp.
        An upload imported before snapshots were kept loads `files/`."""
        d = upload_path(self.uid) / "imported" / str(meta.get("stamp"))
        return sorted(p for p in d.iterdir() if p.is_file()) if meta.get("stamp") and d.is_dir() else files(self.uid)

    def load(self, paths: list[Path] | None = None) -> Case:
        """Build the case from the last import's files, or from `paths` (an import building from its snapshot)."""
        from ..importers.build import build_upload

        meta = read_meta(self.uid)
        paths = self.imported_files(meta) if paths is None else paths
        case, report, net = build_upload(self.id, meta.get("title") or "", paths, upload_path(self.uid) / "work",
                                         costs=cost_file(self.uid))
        case.meta["upload"] = {"id": self.uid, "files": [p.name for p in paths], "created": meta.get("created"),
                               "stamp": meta.get("stamp")}
        case.meta["import_report"] = report.as_dict()
        case.pypsa_network = net  # rides on the loaded case until `network` hands it over (gone with the case)
        return case

    def network(self):
        """The case's `pypsa.Network`: a PyPSA upload's own network, with the loaded case's upload metadata (its
        name, import report and upload record), or the builder's network of any other upload."""
        from ..pypsa_model import meta as M
        from ..pypsa_model.build import network_from_case
        from . import load_case

        case = load_case(self.id)
        net = getattr(case, "pypsa_network", None)
        if net is None and case.meta.get("source_format") == "pypsa":
            net = self.load().pypsa_network  # a case adopted or loaded before its network was handed over
        case.pypsa_network = None  # handed over: the registry's view holds it from here
        if net is None:
            return network_from_case(case)
        gs = net.meta["gs"]
        gs["case"]["name"] = case.name
        for key in ("upload", "import_report", "source_label"):
            if key in case.meta:
                gs["meta"][key] = M.encode(case.meta[key])
        return net


def provider_for(case_id: str) -> UploadProvider | None:
    """The provider for an upload case id, if the upload exists on disk (works in fresh worker processes)."""
    if not case_id.startswith(PREFIX):
        return None
    uid = case_id[len(PREFIX):]
    try:
        if not (upload_path(uid) / "upload.json").is_file():
            return None
    except KeyError:
        return None
    return UploadProvider(uid)
