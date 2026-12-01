"""Upload API: "Open case…" in the UI. See docs/import.md.

    POST   /api/uploads                         {title?} → {id}
    PUT    /api/uploads/{id}/files/{name}       raw file body (zips are expanded at import)
    DELETE /api/uploads/{id}/files/{name}       remove one file (then import again)
    POST   /api/uploads/{id}/import             import → {case, report}; then open it with POST /api/sessions
    GET    /api/uploads                         every upload, newest first
    GET    /api/uploads/{id}                    one upload and its import report
    DELETE /api/uploads/{id}                    delete its files and close its sessions
    PUT    /api/sessions/{sid}/costs/{name}     load generator costs (CSV, MATPOWER .m, PowerWorld .aux) into a session

Files go to `$CHATLMP_DATA/uploads/` on this machine and nowhere else; the server listens on 127.0.0.1 only.
"""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import numpy as np
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel

from ..cases import forget
from ..cases import uploads as U
from ..importers.build import FORMAT_LABEL, PYPSA_KINDS, local_text
from ..importers.build import import_upload as _build_and_swap
from ..session import Session
from .deps import get_session, store
from .serialize import FastJSON

router = APIRouter(tags=["uploads"])


class NewUpload(BaseModel):
    title: str | None = None


def _missing(e: KeyError) -> str:
    """A KeyError's text as written ("no upload 'x'"): its str() would quote it again."""
    return str(e.args[0]) if e.args else str(e)


def _view(meta: dict) -> dict:
    rep = U.read_report(meta["id"]) if meta.get("imported") else None
    return {**meta, "report": rep}


@router.post("/api/uploads", response_class=FastJSON)
def new_upload(req: NewUpload):
    uid = U.create(req.title)
    return {"id": uid, "case_id": U.PREFIX + uid, "dir": str(U.upload_path(uid))}


async def _receive(request: Request, dest: Path, name: str) -> Path:
    """Stream the request body into `dest` as it arrives, refusing it (413) once it passes `U.MAX_FILE_BYTES`: the body
    is never held in memory, and nothing is left behind on any failure."""
    n, buf = 0, bytearray()
    try:
        with open(dest, "wb") as fh:
            async for c in request.stream():
                n += len(c)
                if n > U.MAX_FILE_BYTES:
                    raise HTTPException(413, U.too_large(name))
                buf += c
                if len(buf) >= 1 << 22:
                    await run_in_threadpool(fh.write, buf)
                    buf.clear()
            await run_in_threadpool(fh.write, buf)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return dest


@router.put("/api/uploads/{uid}/files/{name}", response_class=FastJSON)
async def put_file(uid: str, name: str, request: Request):
    """Store one file, whole or not at all: it arrives under a temporary name and replaces any file of its name only
    once complete."""
    try:
        U.read_meta(uid)
        part = U.part_path(uid)
    except KeyError as e:
        raise HTTPException(404, _missing(e)) from None
    p = U.keep_file(uid, name, await _receive(request, part, U.safe_name(name)))
    return {"name": p.name, "bytes": p.stat().st_size}


@router.delete("/api/uploads/{uid}/files/{name}", response_class=FastJSON)
def delete_file(uid: str, name: str):
    """Remove one file from the upload, so an import that a file made fail can be run again without it. Nothing is
    re-imported here: the model changes at the next import."""
    try:
        return {"deleted": name, "files": U.remove_file(uid, name)}
    except KeyError as e:
        raise HTTPException(404, _missing(e)) from None


def _import(uid: str) -> dict:
    """Import the upload (`importers.build.import_upload`: build, then swap the case in), closing this server's
    sessions on the case it replaces."""
    return _build_and_swap(uid, close_sessions=_close_sessions)


@router.post("/api/uploads/{uid}/import", response_class=FastJSON)
async def import_upload(uid: str):
    try:
        return await run_in_threadpool(_import, uid)
    except KeyError as e:
        raise HTTPException(404, _missing(e)) from None
    except Exception as e:  # a bad file is the user's to fix: say what failed, naming no folder of this machine
        raise HTTPException(422, _local(f"{type(e).__name__}: {e}", uid)) from None


_local = local_text  # an error with this machine's folders taken out (importers/build.py)


@router.get("/api/uploads", response_class=FastJSON)
def list_uploads():
    return {"uploads": [_view(m) for m in U.list_uploads()], "dir": str(U.uploads_dir()),
            "formats": list(FORMAT_LABEL.values())}


@router.get("/api/uploads/{uid}", response_class=FastJSON)
def get_upload(uid: str):
    try:
        return _view(U.read_meta(uid))
    except KeyError as e:
        raise HTTPException(404, _missing(e)) from None


def _close_sessions(case_id: str) -> int:
    with store.lock:
        gone = [sid for sid, s in store.sessions.items() if s.base_case.id == case_id]  # never builds a view
    for sid in gone:
        store.close(sid)  # its jobs stop and its sockets are told
    return len(gone)


@router.delete("/api/uploads/{uid}", response_class=FastJSON)
def delete_upload(uid: str):
    case_id = U.PREFIX + uid
    try:
        U.delete(uid)
    except KeyError as e:
        raise HTTPException(404, _missing(e)) from None
    forget(case_id)
    return {"deleted": uid, "sessions_closed": _close_sessions(case_id)}


def _load_costs(s: Session, name: str, path: Path) -> dict:
    from ..importers.build import read_costs
    from ..importers.report import ImportReport

    rep = ImportReport("costs", files=[name])
    with s.lock:  # read against the network the table is applied to
        c = s.case
        base = (c.meta.get("cost_models") or {}).get("default", c.gencost)
        if base is None:
            from ..model.costs import default_gencost

            base = default_gencost(c)
        g = read_costs(path, c, base, rep)
        if not rep.counts.get("generator costs"):  # nothing matched: refused (422), not an "uploaded" copy of the base
            why = "; ".join(w["message"] + (f" ({', '.join(w['examples'])})" if w["examples"] else "")
                            for w in rep.warnings)
            raise ValueError("no generator cost in the file matches a generator of this case"
                             + (f": {why}" if why else ""))
        # the session's own table, by unit name, in the edit itself: it follows structural edits, undo takes it back,
        # and the log (snapshots, Copy as CLI, an export) carries it; the case every session shares is never written
        s.apply({"op": "cost_model", "model": "uploaded",
                 "costs": {str(nm): [float(x) for x in row] for nm, row in zip(s.view.gen_names, np.asarray(g))}})
        up = c.meta.get("upload")
        pypsa = bool(up) and U.read_meta(up["id"]).get("format") in PYPSA_KINDS
        if pypsa:  # a PyPSA upload keeps its own costs (docs/import.md): a kept file would never be applied
            rep.warn("a PyPSA upload keeps its own costs: these apply to this session (and what it saves) and are not "
                     "kept with the upload, so a reopened upload has the network's costs", key="costs-not-kept")
        out = {"report": rep.as_dict(), "cost_models": s.cost_models(), "cost_model": s.state.cost_model}
    if up and not pypsa:  # parsed: keep it with the upload, so the costs come back when it is reopened
        U.keep_costs(up["id"], path)
        forget(U.PREFIX + up["id"])  # the next session rebuilds from the files, kept costs included
    return out


@router.put("/api/sessions/{sid}/costs/{name}", response_class=FastJSON)
async def put_costs(name: str, request: Request, s: Session = Depends(get_session)):
    """Load generator costs into the session as its "uploaded" cost model and switch to it. The file is
    parsed from a temporary folder first: one that fails is refused (422) and kept nowhere. For an uploaded case a
    file that parses is kept with the upload (in its `costs/` folder, never with the model's files), so the costs
    come back when it is reopened; a PyPSA upload keeps its own costs, so there the file is not kept and the reply's
    report says so."""
    U.uploads_dir().mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix=".costs-", dir=U.uploads_dir()))
    try:
        path = await _receive(request, tmp / U.safe_name(name), U.safe_name(name))
        try:
            return await run_in_threadpool(_load_costs, s, U.safe_name(name), path)
        except Exception as e:  # noqa: BLE001 - a bad file is the user's to fix: say what failed
            raise HTTPException(422, f"{U.safe_name(name)} could not be read as generator costs: "
                                     f"{str(e).replace(str(tmp) + '/', '')}") from None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
