"""Patches: the edits that turn one network state into another (docs/compare.md).

A state is a case and an ordered edit list (`target.Resolved`: a snapshot, a run's target, or the case alone), and
its id is the snapshot id it has. `diff(base, other)` is the patch from base to other. When other's edits extend
base's it is exactly the edits other adds, applied on top of base; otherwise it is other's whole list, applied to
the bare case. Either way, applying it where it says gives other's state, so other's snapshot id.

`compare --patch-out` writes a patch as a document; every targeted command reads one back with `--edits-file`, which
also takes a plain JSON list of edits. A patch is refused on any state but the one it applies to. In a sweep's or a
tune's spec, `inputs.edits_file` is read when the spec is loaded (`fold_spec`), so the spec holds edits, never a path.

The patch format lives only in this module, and edits are compared as opaque canonical JSON, so when edits follow
PyPSA's add/remove component API (generators, loads, branches) this is the one place that has to follow.
"""
from __future__ import annotations

import json
from pathlib import Path

from .. import brand
from . import store
from .errors import AgentError
from .hashing import canonical
from .target import Resolved

FORMAT = "edit-patch"
VERSION = 1
FILE_HELP = f"a JSON list of edits, or a patch from `{brand.COMMAND} compare --patch-out`"


def bare(r: Resolved) -> Resolved:
    """The state's case with no edits."""
    return Resolved(r.case_id, [], None, r.case_fp)


def diff(base: Resolved, other: Resolved) -> dict:
    """The patch document that turns `base` into `other` (two states of one case)."""
    if (base.case_id, base.case_fp) != (other.case_id, other.case_fp):
        raise AgentError("invalid_input", f"a patch joins two states of one case, not {base.case_id!r} and "
                         f"{other.case_id!r}", "compare two snapshots or runs of the same case")
    n = len(base.edits)
    exact = canonical(other.edits[:n]) == canonical(base.edits)  # other extends (or equals) base
    onto = base if exact else bare(other)
    return {"format": FORMAT, "version": VERSION, "case": other.case_id, "case_fp": other.case_fp,
            "from": base.snapshot_id, "to": other.snapshot_id, "exact": exact, "apply_to": onto.snapshot_id,
            "edits": list(other.edits[n:] if exact else other.edits)}


def apply_args(doc: dict) -> str:
    """The target flags a patch applies to (with `--edits-file`): the base's snapshot (compare saves it), or the case."""
    if doc["apply_to"] != Resolved(doc["case"], [], None, doc.get("case_fp")).snapshot_id:
        return f"--snapshot {doc['apply_to']}"
    return f"--case {doc['case']}"


def writable(path: str) -> Path:
    """Where a patch may be written: a new file, or an existing patch (any other file is left alone)."""
    p = Path(path).expanduser()
    if p.is_dir():
        raise AgentError("invalid_input", f"{p} is a directory", "give a file path, e.g. patch.json")
    if p.exists() and not _is_patch_file(p):
        raise AgentError("refused", f"{p} exists and is not a patch, so it is left alone",
                         "pick a new path, or remove the file first")
    return p


def write(doc: dict, path: str) -> str:
    with store.locked(Path(path).expanduser().parent):  # nothing else lands between the check and the write
        p = writable(path)
        store.atomic_write(p, json.dumps(doc, indent=1) + "\n")
    return str(p.resolve())


def _is_patch_file(p: Path) -> bool:
    try:
        doc = json.loads(p.read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return False
    return isinstance(doc, dict) and doc.get("format") == FORMAT


def read(path: str) -> tuple[list, dict | None]:
    """The edits in an `--edits-file`, and the patch document when it is one (to check where it is applied).

    Errors name the line or the item's position, never the content: over MCP an agent names the file, and its text
    must not leak."""
    from .bundled_examples import is_file

    p = Path(path).expanduser()
    if not is_file(p):
        raise AgentError("not_found", f"no edits file {path!r}", f"--edits-file takes {FILE_HELP}")
    try:
        doc = json.loads(p.read_text())
    except (OSError, UnicodeDecodeError):
        raise AgentError("invalid_input", f"edits file {path!r} is not readable text", f"--edits-file takes {FILE_HELP}") from None
    except json.JSONDecodeError as e:
        raise AgentError("invalid_input", f"edits file {path!r} is not JSON (line {e.lineno})",
                         f"--edits-file takes {FILE_HELP}") from None
    patch = None
    if isinstance(doc, dict) and doc.get("format") == FORMAT:
        if doc.get("version") != VERSION or not isinstance(doc.get("edits"), list) or not isinstance(
                doc.get("exact"), bool) or not all(isinstance(doc.get(k), str) for k in ("case", "apply_to")):
            raise AgentError("invalid_input", f"{path!r} is not a version-{VERSION} patch this tool can apply",
                             f"re-create it with `{brand.COMMAND} compare … --patch-out {path}`")
        edits, patch = doc["edits"], doc
    elif isinstance(doc, list):
        edits = doc
    else:
        raise AgentError("invalid_input", f"edits file {path!r} holds no edits", f"--edits-file takes {FILE_HELP}")
    from .target import EDITS, parse_edit

    for i, e in enumerate(edits):
        try:
            parse_edit(e)
        except Exception:  # parse_edit's and pydantic's messages quote the edit
            op = _op(e)
            what = f" ({op})" if op in EDITS else ""
            raise AgentError("invalid_input", f"item {i + 1} of edits file {path!r}{what} is not a valid edit",
                             f"each item is an edit: an op ({', '.join(EDITS)}) and its fields "
                             f"(`{brand.COMMAND} edits` lists them)") from None
    return list(edits), patch


def fold_spec(spec: dict) -> dict:
    """A sweep's or tune's spec with `inputs.edits_file` read into its `edits`, after the spec's own (as a target
    applies `--edits-file` after `--edit`). The spec, and so the run id and the job, then hold the edits, never a path:
    a detached runner starts in its run directory, and a changed file is a new run."""
    inputs = spec.get("inputs")
    if not isinstance(inputs, dict) or inputs.get("edits_file") is None:
        return spec
    path = inputs["edits_file"]
    if not isinstance(path, str):
        raise AgentError("invalid_input", "inputs.edits_file is a file path", f"it takes {FILE_HELP}")
    edits, doc = read(path)
    own = list(spec.get("edits") or [])
    if doc is not None:  # a patch applies to one state: the spec's case, snapshot and edits must give it
        from .scenario import parameters_used
        from .target import resolve

        if parameters_used(own):
            raise AgentError("invalid_input", "the patch in inputs.edits_file applies to one state, and the spec's "
                             "edits vary it with parameters", "copy the patch's edits into the spec's `edits`")
        check(doc, resolve({"case": spec.get("case"), "snapshot": spec.get("snapshot"), "edits": own}))
    return {**spec, "inputs": {k: v for k, v in inputs.items() if k != "edits_file"}, "edits": [*own, *edits]}


def _op(e) -> str | None:
    if isinstance(e, str):
        s = e.strip()
        if not s.startswith("{"):
            return s.split()[0] if s else None
        try:
            e = json.loads(s)
        except json.JSONDecodeError:
            return None
    op = e.get("op") if isinstance(e, dict) else None
    return op if isinstance(op, str) else None


def check(doc: dict, before: Resolved) -> None:
    """Refuse a patch on any state but the one it applies to (so applying it always gives its `to` state)."""
    if doc["case"] != before.case_id:
        raise AgentError("invalid_input", f"the patch is for case {doc['case']!r}, not {before.case_id!r}",
                         f"patches do not cross cases: apply it with `{apply_args(doc)} --edits-file …`")
    if doc.get("case_fp") and doc["case_fp"] != before.case_fp:
        raise AgentError("unavailable", f"the patch was made on another build of {doc['case']!r} (fingerprint "
                         f"{doc['case_fp']}, now {before.case_fp})",
                         f"compare the two states again on the current case (`{brand.COMMAND} compare`)")
    if before.snapshot_id != doc["apply_to"]:
        what = "the state it was made from" if doc["exact"] else "the bare case"
        raise AgentError("invalid_input", f"the patch applies to {what} ({doc['apply_to']}), not to state "
                         f"{before.snapshot_id}",
                         f"use `{apply_args(doc)} --edits-file …` with no other --snapshot or --edit; to reuse its "
                         "edits elsewhere, pass them as a plain list")
