"""`edit`: write, list and check edits that add, remove and set network elements (docs/flexibility.md).

    chatlmp edit add gen name=my-ccgt bus=1858 pmax=500 --edits-file plan.json    print the op; append it
    chatlmp edit remove branch=1855-1858-1 --edits-file plan.json
    chatlmp edit set gen=12 pmax=400 cost=22 --edits-file plan.json
    chatlmp edit list --edits-file plan.json                                       the file's ops, as shorthand
    chatlmp edit check --case texas2k --edits-file plan.json                       apply them without solving

`add`, `remove`, `set` and `list` never load a case: they validate the op's shape and write it. `check` applies every
edit to the target in a session, as a solve would, and reports each edit's label, what it added, removed and
islanded, the dead load, repeated edits, and the snapshot id the edits make. Any command then takes the same edits
(`--edits-file plan.json`, or `--edit` per op). Over MCP this is the one tool `edit`, with the same `command` words.
"""
from __future__ import annotations

import json
import shlex
from pathlib import Path

from pydantic import Field

from ... import brand
from .. import patch, store
from ..errors import AgentError
from ..ops import Input, Op, register
from ..target import EDITS, _not_a_folder, _value, _words, parse_edit

ACTIONS = ("add", "remove", "set", "list", "check")
# `edit add <kind> …`: the element kind (and the branch kinds) → the op and its fixed fields
ADD_KINDS = {"bus": ("add_bus", {}), "branch": ("add_branch", {}), "line": ("add_branch", {"kind": "line"}),
             "transformer": ("add_branch", {"kind": "transformer"}), "gen": ("add_gen", {}), "unit": ("add_gen", {}),
             "load": ("add_load", {})}
EXAMPLES = [
    f"{brand.COMMAND} edit add bus name='Pecos West 345' number=90001 kv=345 lon=-103.5 lat=31.4 --edits-file plan.json",
    f"{brand.COMMAND} edit add gen name=my-ccgt bus=90001 pmax=500 fuel=gas cost=24.5 --edits-file plan.json",
    f"{brand.COMMAND} edit add line name=pecos-tie from=90001 to=1858 x=0.0083 r=0.0009 b=0.12 rate=1200 "
    "--edits-file plan.json",
    f"{brand.COMMAND} edit remove branch=1855-1858-1 --edits-file plan.json",
    f"{brand.COMMAND} edit set gen=12 pmax=400 cost=22 --edits-file plan.json",
    f"{brand.COMMAND} edit check --case texas2k --edits-file plan.json",
]

USAGE = {"add": EXAMPLES[1], "remove": EXAMPLES[3], "set": EXAMPLES[4]}


class EditIn(Input):
    command: list[str] = Field(min_length=1, description="add | remove | set | list | check, then for add, remove and "
                                                         "set the op: '<kind> key=value …' (add gen name=x bus=1858 "
                                                         "pmax=500), 'gen=12 pmax=400', a full op ('add_gen …') or JSON")
    edits_file: str | None = Field(None, description="add, remove, set: append the op to this file (a JSON list, "
                                                     "created if missing; a patch is left alone); list, check: the "
                                                     f"edits to read, as every command reads them ({patch.FILE_HELP})")
    case: str | None = Field(None, description="check: a case id (required unless a snapshot is given)")
    snapshot: str | None = Field(None, description="check: a snapshot id whose edits come first")
    edits: list[dict | str] = Field(default_factory=list, description="check and list: more edits, before the file's "
                                                                      "(as on every command)")
    limit: int = Field(25, ge=1, le=100000, description="check: rows of each list (dead buses, edits)")


def _sentence(words: list[str]) -> list[str]:
    """The op's words: a quoted sentence ('gen name=x bus=1') is split; a quoted value (name=Pecos West 345) is not."""
    out: list[str] = []
    for w in words:
        head = w.strip().split(None, 1)[0] if w.strip() else ""
        if w.strip().startswith("{") or "=" in head or not any(c.isspace() for c in w.strip()):
            out.append(w.strip())
        else:
            out.extend(_words(w))
    return [w for w in out if w]


def _op(action: str, words: list[str]) -> dict:
    """The op an `edit add|remove|set` sentence describes, validated (`target.parse_edit`)."""
    if not words:
        raise AgentError("usage", f"edit {action}: give the op", f"e.g. `{USAGE[action]}`")
    if len(words) == 1 and words[0].startswith("{"):
        op = parse_edit(words[0])
    else:
        head = words[0]
        if head in EDITS:  # a full op: `edit add add_gen name=…`
            op = parse_edit(" ".join(shlex.quote(w) for w in words))
        else:
            doc: dict = {}
            rest = words
            if action == "add":
                if head not in ADD_KINDS:
                    raise AgentError("usage", f"edit add: {head!r} is not an element kind",
                                     f"kinds: {', '.join(ADD_KINDS)}, e.g. `{EXAMPLES[0]}`")
                name, fixed = ADD_KINDS[head]
                doc = {"op": name, **fixed}
                rest = words[1:]
            else:
                doc = {"op": action}
                if "=" not in head and len(words) > 1 and head in ("bus", "branch", "gen", "load"):
                    doc[head] = _value(words[1])  # `remove gen my-ccgt`
                    rest = words[2:]
            for kv in rest:
                k, eq, v = kv.partition("=")
                if not eq:
                    raise AgentError("usage", f"edit {action}: {kv!r} is not key=value", f"e.g. `{EXAMPLES[0]}`")
                doc[k] = _value(v)
            op = parse_edit(doc)
    want = {"add": ("add_bus", "add_branch", "add_gen", "add_load"), "remove": ("remove",), "set": ("set",)}[action]
    if op["op"] not in want:
        raise AgentError("usage", f"edit {action} writes {' or '.join(want)} ops, not {op['op']}",
                         f"`{brand.COMMAND} edit {'add' if op['op'].startswith('add_') else op['op']} …`, or put any "
                         "op in a file with --edit")
    return op


def shorthand(op: dict) -> str:
    """The op as `--edit` shorthand: `add_gen name=my-ccgt bus=5001 pmax=500.0` (quoted where a value has spaces)."""
    parts = [op["op"]]
    for k, v in op.items():
        if k == "op":
            continue
        if isinstance(v, str):
            text = v
            try:  # a string that would read back as a number or JSON keeps its quotes
                json.loads(v)
                text = json.dumps(v)
            except json.JSONDecodeError:
                pass
            # quoted where `parse_edit`'s shlex split would change it: whitespace, quotes, and a backslash (an escape)
            parts.append(f"{k}={shlex.quote(text) if any(c.isspace() or c in '\'\"\\' for c in text) else text}")
        elif isinstance(v, dict) and set(v) == {"kind", "id"}:  # a group
            ident = ",".join(map(str, v["id"])) if isinstance(v["id"], list) else v["id"]
            parts.append(f"{k}={v['kind']}:{ident}")
        else:
            parts.append(f"{k}={json.dumps(v)}")
    return " ".join(parts)


def shell_word(text: str) -> str:
    """One shell word: double quotes when nothing inside needs escaping (the shorthand's own quotes are single)."""
    return f'"{text}"' if not any(c in text for c in '"$`\\!') else shlex.quote(text)


def _append(path: str, op: dict) -> int:
    """Append `op` to an edits file, a JSON list (created if missing), and return its count. A patch applies to one
    state, and any other file holds no list of edits: both are left alone (`patch.read` says why). Locked, so calls in
    flight together (MCP threads, parallel CLI processes) each land."""
    p = Path(path).expanduser()
    ops: list = []
    _not_a_folder(path)  # the write would fail on it
    with store.locked(p.parent):
        if p.is_file() and p.read_bytes().strip():
            ops, doc = patch.read(path)
            if doc is not None:
                raise AgentError("refused", f"{path!r} is a patch, which applies to one state only, so it is left "
                                 "alone", "append to a plain JSON list: a new file, or the patch's `edits` copied into one")
        ops.append(op)
        store.atomic_write(p, json.dumps(ops, indent=1) + "\n")
    return len(ops)


def run_edit(inp: EditIn, ctx) -> dict:
    words = _sentence(inp.command)
    if not words or words[0] not in ACTIONS:
        raise AgentError("usage", f"edit: the first word is one of {', '.join(ACTIONS)}, not {words[0] if words else ''!r}",
                         f"e.g. `{EXAMPLES[0]}`")
    action, rest = words[0], words[1:]
    if action in ("add", "remove", "set"):
        op = _op(action, rest)
        count = _append(inp.edits_file, op) if inp.edits_file else None
        out = {"action": action, "op": op, "shorthand": shorthand(op), "edit": f"--edit {shell_word(shorthand(op))}",
               "appended": str(Path(inp.edits_file).expanduser()) if inp.edits_file else None, "count": count}
        case = inp.case or "<case>"  # a case given here is named; otherwise the agent picks one
        nxt = (f"{brand.COMMAND} edit check --case {case} --edits-file {inp.edits_file}" if inp.edits_file else
               f"{brand.COMMAND} dc --case {case} {out['edit']}")
        return {**out, "next": [nxt, f"{brand.COMMAND} edits"]}
    if rest:
        raise AgentError("usage", f"edit {action} takes no op words ({' '.join(rest)!r})",
                         f"`{brand.COMMAND} edit {action} --edits-file plan.json`")
    if action == "list":
        if inp.edits_file:
            _not_a_folder(inp.edits_file)
        ops = list(inp.edits) + (patch.read(inp.edits_file)[0] if inp.edits_file else [])
        if not ops:
            raise AgentError("usage", "edit list: give --edits-file (or --edit)", f"`{brand.COMMAND} edit list "
                                                                                 "--edits-file plan.json`")
        parsed = [parse_edit(e) for e in ops]
        return {"action": "list", "file": inp.edits_file, "count": len(parsed),
                "edits": [{"i": i + 1, "op": op, "shorthand": shorthand(op)} for i, op in enumerate(parsed)],
                "next": [f"{brand.COMMAND} edit check --case {inp.case or '<case>'} --edits-file "
                         f"{inp.edits_file or 'plan.json'}"]}
    return check(inp)


def check(inp: EditIn) -> dict:
    """Apply the edits to the target in a session, without solving, and say what they did. The target is read as any
    command's: the snapshot's edits, then --edit's, then the file's (a patch only on the state it applies to)."""
    import numpy as np

    from ...session import Session
    from ..target import TargetIn, resolve

    r = resolve(TargetIn(case=inp.case, snapshot=inp.snapshot, edits=inp.edits, edits_file=inp.edits_file))
    s = Session(r.case_id)
    if s.net is None:
        raise AgentError("invalid_input", f"{r.case_id} is a PTDF-form market case: it has no network to edit",
                         "use a grid case (texas2k, ieee118, ieee300, an upload)")
    rows = []
    for i, op in enumerate(r.edits):
        try:
            e = s.apply(op)
        except AgentError as ex:
            ex.message = f"edit {i + 1} ({op['op']}): {ex.message}"
            ex.details = {"edit": op, "index": i + 1, **ex.details}
            raise
        except (ValueError, KeyError, IndexError) as ex:
            from ..errors import from_exception

            err = from_exception(ex)
            err.message = f"edit {i + 1} ({op['op']}): {err.message}"
            err.details = {"edit": op, "index": i + 1}
            raise err from None
        st = e.structure()
        rows.append({"i": i + 1, "op": op, "label": e.label,
                     **{k: v for k, v in st.items() if v}})
    # repeats: the same op twice, and the same attribute of one element set more than once (the last one wins)
    seen: dict = {}
    repeats = []
    for i, op in enumerate(r.edits):
        key = json.dumps(op, sort_keys=True)
        if key in seen:
            repeats.append({"i": i + 1, "same_as": seen[key], "op": op})
        else:
            seen[key] = i + 1
    sets: dict = {}
    overridden = []
    for i, op in enumerate(r.edits):
        if op["op"] != "set":
            continue
        kind = next(k for k in ("bus", "branch", "gen", "load") if k in op)
        for a in op:
            if a in ("op", kind):
                continue
            key = (kind, str(op[kind]), a)
            if key in sets:
                overridden.append({"i": i + 1, "overrides": sets[key], "element": f"{kind}={op[kind]}", "attr": a})
            sets[key] = i + 1
    topo, pd, view = s.topo, s.pd, s.view
    dead = np.flatnonzero(~topo.live & (np.abs(pd) > 1e-9))
    net = s.net
    from ...pypsa_model.fingerprint import network_fingerprint

    return {
        "action": "check", "case": r.case_id, "snapshot": r.snapshot_id, "edits": len(r.edits),
        "network": {"fingerprint": network_fingerprint(net), "edited": bool(s.network_edits()),
                    "buses": len(net.buses), "branches": len(net.lines) + len(net.transformers),
                    "gens": len(net.generators), "loads": len(net.loads),
                    "added": s.elements_added(), "removed": s.elements_removed()},
        "islands": {"live": int(len(topo.refs)), "dead_buses": int((~topo.live).sum()),
                    "dead_load_mw": round(float(pd[dead].sum()), 1),
                    "dead_loaded_buses": [str(view.bus_names[i]) for i in dead[: inp.limit]]},
        "repeated": repeats, "overridden": overridden,
        "applied": rows[: inp.limit],
        "next": [f"{brand.COMMAND} dc --case {r.case_id}" + (f" --edits-file {inp.edits_file}" if inp.edits_file else ""),
                 f"{brand.COMMAND} snapshot create --case {r.case_id}" +
                 (f" --edits-file {inp.edits_file}" if inp.edits_file else "") + " --label <label>"],
    }


register(Op("edit", "Write, list and check edits that add, remove and set buses, branches, units and loads",
            EditIn, run_edit, group="model", side_effects=True, examples=EXAMPLES,
            next=[f"{brand.COMMAND} edits", f"{brand.COMMAND} dc --case texas2k --edits-file plan.json",
                  "docs/flexibility.md"]))
