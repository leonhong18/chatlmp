"""The generic curation store and queue: a person's decisions on the matcher's output, per market.

It works on any market's targets and sites (a market package supplies them). **Each market's decisions live in a
folder of its own**, under `$CHATLMP_MARKETS_CURATION` or the market's own data root:

    $CHATLMP_MARKETS_CURATION/<market>/     when that variable is set
    $CHATLMP_DATA/<market>/curation/         otherwise (the market's own data: never the release folder
                                             $CHATLMP_DATA/markets/<market>/, which `markets fetch` replaces)

    decisions.csv    one row per curated target: the current decision (the matcher reads it, curated > auto)
    deferred.json    targets skipped for now: they go to the end of the queue
    journal.jsonl    every change, append-only, with the row before and after: undo replays it backwards

**Actions:** `match` (the target is this site), `place` (it is here, a point), `not-in-source` (the physical source
has no site for it; it is here), `reject` (the automatic match is wrong: unplace it and bar that site), and `area`
(the target is in this market area: the curated tier of `areas.assign`).

Every row carries its provenance: `owner-curated` for the decisions of the curation's owner (actor `owner`: the person who runs the tool), `agent-curated`
for any other actor. **Every write that makes a decision names its actor** (`decide`, `clear`, `defer` and
`import_` take it with no default; `undo` only restores rows the journal already holds, and its entry names the
undoer when given, else the undone step's actor), and the provenance always follows the actor, never a column of a
file: an import makes a row the owner's only when the owner vouches for it (`import_(..., owner_rows=True)`). Only the owner's rows are reference
truth (`Matcher.truth`): an agent's row places its target, with its provenance in `Placement.review`, but never
trains the model or is held out as truth. Writes take a file lock, append the journal entry first, then rewrite the
table whole (a temporary file and one rename). Free text a spreadsheet would run as a formula is written with a
leading quote.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import fcntl
import json
import math
import os
import re
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any

from chatlmp.agent import testhooks

from .matcher import OWNER_CURATED, Placement

ACTIONS = ("match", "place", "not-in-source", "reject", "area")
PLACING = ("match", "place", "not-in-source")
COLUMNS = ["target", "action", "site", "lon", "lat", "site_name", "area", "note", "provenance", "actor", "decided_at",
           "prior_method", "prior_site", "prior_lon", "prior_lat"]
FORMAT, VERSION = "chatlmp-markets/node-curation", 1
OWNER, AGENT_CURATED = "owner", "agent-curated"
TEXT, FORMULA = ("note", "site_name"), ("=", "+", "-", "@", "\t", "\r")
CURATION_ENV = "CHATLMP_MARKETS_CURATION"
_MARKET = re.compile(r"^[a-z][a-z0-9_-]*$")


def _data() -> Path:
    data = os.environ.get("CHATLMP_DATA")
    if not data:
        from chatlmp import config

        data = str(config.DATA)
    return Path(data)


def _checked(market: str) -> str:
    if not _MARKET.match(market or ""):
        raise ValueError(f"market id {market!r}: lower-case letters, digits, '-' and '_' only")
    return market


def market_root(market: str) -> Path:
    """The market's network release folder, `$CHATLMP_DATA/markets/<market>` (read at call time):
    `chatlmp markets fetch <market>` replaces it whole, so nothing a person makes is kept here (`own_root`)."""
    return _data() / "markets" / _checked(market)


def own_root(market: str) -> Path:
    """A market's own data, `$CHATLMP_DATA/<market>` (read at call time): the files a person imported, curation and
    results, outside the release folder a fetch replaces."""
    return _data() / _checked(market)


def curation_root(market: str) -> Path:
    """Where a market's decisions live: `$CHATLMP_MARKETS_CURATION/<market>`, else `<own_root>/curation`, never inside
    the release folder (`market_root`), which a fetch replaces."""
    own = os.environ.get(CURATION_ENV)
    if own:
        return Path(own) / _checked(market)
    return own_root(market) / "curation"


def provenance(actor: str) -> str:
    return OWNER_CURATED if actor == OWNER else AGENT_CURATED


def _actor(actor: Any) -> str:
    """Who writes: a non-blank string (`owner` for the curation's owner), never assumed."""
    if not isinstance(actor, str) or not actor.strip():
        raise ValueError(f"actor {actor!r}: every curation write names who makes it ('owner' or the agent's id)")
    return actor


def _now() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def _num(v: Any) -> float | None:
    if v is None or v == "":
        return None
    f = float(v)
    return f if math.isfinite(f) else None


def _site(v: Any) -> Any:
    """A site id as stored, in its own type: an integer stays one, and text that is an integer's own spelling (an OSM
    id read back from the CSV, `42`, or a table's `42.0`) reads back as that integer; any other text is kept as it is,
    so `0042` is not 42. The matcher compares site ids as text, so a market whose ids are text finds its `42` too."""
    if v is None or v == "":
        return None
    if isinstance(v, int) and not isinstance(v, bool):
        return v
    s = str(v)
    m = re.fullmatch(r"(-?\d+)(\.0+)?", s)
    return int(m.group(1)) if m and str(int(m.group(1))) == m.group(1) else s


def _formula(v: Any) -> bool:
    return isinstance(v, str) and v.lstrip("'").startswith(FORMULA)


class CurationStore:
    """One market's decisions. `bbox` (lon0, lat0, lon1, lat1), when given, refuses a position outside it."""

    def __init__(self, root: Path | str, bbox: tuple[float, float, float, float] | None = None):
        self.root = Path(root)
        self.bbox = bbox

    @classmethod
    def for_market(cls, market: str, bbox: tuple | None = None) -> "CurationStore":
        return cls(curation_root(market), bbox)

    # ---- files ---------------------------------------------------------------------------------------------
    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        self.root.mkdir(parents=True, exist_ok=True)
        with open(self.root / ".lock", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)

    def _write(self, name: str, text: str) -> None:
        p = self.root / name
        tmp = p.with_suffix(p.suffix + ".tmp")
        tmp.write_text(text)
        testhooks.at(f"markets.curation.replace.{name}")
        tmp.replace(p)

    def _rows(self) -> dict[str, dict]:
        import csv

        p = self.root / "decisions.csv"
        if not p.is_file():
            return {}
        out, errs = {}, []
        with open(p, newline="") as f:
            rd = csv.DictReader(f)
            for r in rd:
                for c in TEXT:
                    v = r.get(c)
                    if v and _formula(v) and v.startswith("'"):
                        r[c] = v[1:]
                t = self._typed(r)
                bad = _invalid(t)
                if bad:
                    errs.append(f"line {rd.line_num}: {bad}")
                    continue
                out[_key(t)] = t
        if errs:  # a decision edited by hand is never dropped without a word: the file is refused
            raise ValueError(f"{p}: {len(errs)} decision row(s) this build cannot apply; repair the file by hand:\n  "
                             + "\n  ".join(errs[:50]))
        return out

    @staticmethod
    def _typed(r: Mapping) -> dict:
        out = {c: (r.get(c) if r.get(c) not in ("",) else None) for c in COLUMNS}
        for c in ("lon", "lat", "prior_lon", "prior_lat"):
            out[c] = _num(out[c])
        for c in ("site", "prior_site"):
            out[c] = _site(out[c])
        return out

    def _save_rows(self, rows: Mapping[str, dict]) -> None:
        import csv
        import io

        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\n")
        w.writeheader()
        for k in sorted(rows):
            r = {c: rows[k].get(c) for c in COLUMNS}
            for c in TEXT:
                if _formula(r[c]):
                    r[c] = f"'{r[c]}"
            w.writerow({c: ("" if v is None else v) for c, v in r.items()})
        self._write("decisions.csv", buf.getvalue())

    def _deferred(self) -> dict[str, str]:
        p = self.root / "deferred.json"
        return json.loads(p.read_text()) if p.is_file() else {}

    def _journal(self, repair: bool = False) -> list[dict]:
        p = self.root / "journal.jsonl"
        if not p.is_file():
            return []
        lines = p.read_text().splitlines(keepends=True)
        out = []
        for n, x in enumerate(lines):
            if not x.strip():
                continue
            try:
                out.append(json.loads(x))
            except ValueError:
                if any(y.strip() for y in lines[n + 1:]):
                    raise RuntimeError(f"{p}, line {n + 1}: not a journal entry; repair the file by hand") from None
                if repair:  # a write cut short: its step never reached the tables
                    os.truncate(p, len("".join(lines[:n]).encode()))
                break
        return out

    def _append(self, entry: dict) -> dict:
        j = self._journal(repair=True)
        entry = {"id": (j[-1]["id"] + 1) if j else 1, "at": _now(), **entry}
        with open(self.root / "journal.jsonl", "a") as f:
            f.write(json.dumps(entry) + "\n")
        testhooks.at("markets.curation.journal-appended")
        return entry

    # ---- reading -------------------------------------------------------------------------------------------
    def decisions(self) -> dict[str, dict]:
        return self._rows()

    def deferred(self) -> dict[str, str]:
        return self._deferred()

    def journal(self, limit: int | None = None) -> list[dict]:
        j = self._journal()
        return j[-limit:] if limit else j

    def state_stamp(self) -> float:
        p = self.root / "journal.jsonl"
        return p.stat().st_mtime if p.is_file() else 0.0

    # ---- writing -------------------------------------------------------------------------------------------
    def _decision(self, target: str, action: str, actor: str, site=None, lon=None, lat=None, site_name=None,
                  area=None, note=None, prior: Mapping | None = None) -> dict:
        if not isinstance(target, str) or not target.strip():
            raise ValueError(f"bad target {target!r}")
        if action not in ACTIONS:
            raise ValueError(f"action must be one of {', '.join(ACTIONS)}, not {action!r}")
        if action in ("place", "not-in-source") and (lon is None or lat is None):
            raise ValueError(f"{action} needs a location (lon, lat)")
        if action == "match" and (site is None or lon is None or lat is None):
            raise ValueError("match needs the site id and its position (lon, lat)")
        if action == "area" and not area:
            raise ValueError("area needs the area id")
        if lon is not None and self.bbox is not None:
            x0, y0, x1, y1 = self.bbox
            if not (x0 <= float(lon) <= x1 and y0 <= float(lat) <= y1):
                raise ValueError(f"({lon}, {lat}) is outside the market's bounds {self.bbox}")
        prior = prior or {}
        keep = action in PLACING
        return {"target": target, "action": action, "site": _site(site) if keep else None,
                "lon": float(lon) if keep and lon is not None else None,
                "lat": float(lat) if keep and lat is not None else None,
                "site_name": site_name if keep else None, "area": area if action == "area" else None,
                "note": note or None, "provenance": provenance(actor), "actor": actor, "decided_at": _now(),
                "prior_method": prior.get("method"), "prior_site": _site(prior.get("site")),
                "prior_lon": _num(prior.get("lon")), "prior_lat": _num(prior.get("lat"))}

    def decide(self, items: Iterable[Mapping], actor: str, op: str = "decide") -> dict:
        """Record decisions as one undoable step, by `actor` (required: `owner` for the curation's owner, else the
        agent's id; the rows' provenance follows it). Each item: target, action, and site/lon/lat/site_name/area/note
        as the action needs, plus `prior` (the automatic placement it replaces: method, site, lon, lat). An `area`
        decision is kept beside a placing one: a target has at most one of each, under keys `<target>` and
        `<target>#area`."""
        actor = _actor(actor)
        new = [self._decision(i["target"], i["action"], actor, i.get("site"), i.get("lon"), i.get("lat"),
                              i.get("site_name"), i.get("area"), i.get("note"), i.get("prior")) for i in items]
        with self._locked():
            rows, dfr = self._rows(), self._deferred()
            changes = []
            for r in new:
                key = _key(r)
                before = rows.get(key)
                if (r["action"] == "reject" and before and before.get("action") == "reject" and r["prior_site"] is None
                        and r["prior_lon"] is None):  # rejected again while unplaced: the earlier bar stands
                    r.update({k: before.get(k) for k in ("prior_method", "prior_site", "prior_lon", "prior_lat")})
                changes.append({"kind": "decision", "key": key, "before": before, "after": r})
                rows[key] = r
                if r["target"] in dfr and r["action"] != "area":
                    changes.append({"kind": "deferred", "key": r["target"], "before": dfr.pop(r["target"]), "after": None})
            entry = self._append({"op": op, "actor": actor, "changes": changes})
            self._save_rows(rows)
            self._write("deferred.json", json.dumps(dfr, indent=1, sort_keys=True))
        return {"journal": entry["id"], "decisions": new}

    def clear(self, targets: Iterable[str], actor: str) -> dict:
        """Remove the decisions on these targets (both the placing and the area one), as one undoable step by `actor`
        (required)."""
        actor = _actor(actor)
        with self._locked():
            rows = self._rows()
            keys = [k for t in targets for k in (t, f"{t}#area") if k in rows]
            changes = [{"kind": "decision", "key": k, "before": rows.pop(k), "after": None} for k in keys]
            entry = self._append({"op": "clear", "actor": actor, "changes": changes})
            self._save_rows(rows)
        return {"journal": entry["id"], "cleared": keys}

    def defer(self, target: str, actor: str, on: bool = True) -> dict:
        """Skip a target for now (`on=False` takes it back), by `actor` (required)."""
        actor = _actor(actor)
        with self._locked():
            dfr = self._deferred()
            before = dfr.get(target)
            if on:
                dfr[target] = _now()
            else:
                dfr.pop(target, None)
            entry = self._append({"op": "defer" if on else "undefer", "actor": actor,
                                  "changes": [{"kind": "deferred", "key": target, "before": before, "after": dfr.get(target)}]})
            self._write("deferred.json", json.dumps(dfr, indent=1, sort_keys=True))
        return {"journal": entry["id"], "deferred": on}

    def undo(self, actor: str | None = None) -> dict:
        """Revert the latest step not yet undone (by `actor` when given). A row changed since is kept and listed
        in `kept`, so an undo never erases a newer decision."""
        with self._locked():
            j = self._journal()
            undone = {e["of"] for e in j if e["op"] == "undo"}
            step = next((e for e in reversed(j) if e["op"] != "undo" and e["id"] not in undone
                         and (actor is None or e.get("actor") == actor)), None)
            if step is None:
                if actor is not None:
                    raise KeyError(f"nothing to undo: no step by actor {actor!r} is left in the journal")
                return {"journal": None, "undone": None, "changes": []}
            rows, dfr = self._rows(), self._deferred()
            done, kept = [], []
            for c in reversed(step["changes"]):
                target = rows if c["kind"] == "decision" else dfr
                cur = target.get(c["key"])
                after = self._typed(c["after"]) if c["kind"] == "decision" and c["after"] else c["after"]
                if not _same(c["kind"], cur, after):
                    kept.append(c)
                    continue
                if c["before"] is None:
                    target.pop(c["key"], None)
                else:
                    target[c["key"]] = self._typed(c["before"]) if c["kind"] == "decision" else c["before"]
                done.append(c)
            entry = self._append({"op": "undo", "of": step["id"], "actor": actor or step.get("actor"),
                                  "changes": [{**c, "before": c["after"], "after": c["before"]} for c in reversed(done)],
                                  **({"kept": sorted({c["key"] for c in kept})} if kept else {})})
            self._save_rows(rows)
            self._write("deferred.json", json.dumps(dfr, indent=1, sort_keys=True))
        return {"journal": entry["id"], "undone": step["id"], "op": step["op"],
                "targets": sorted({c["key"].split("#")[0] for c in done}), "kept": sorted({c["key"] for c in kept})}

    def export(self) -> dict:
        rows = self._rows()
        return {"format": FORMAT, "version": VERSION, "root": self.root.name, "exported_at": _now(),
                "decisions": [rows[k] for k in sorted(rows)], "deferred": self._deferred()}

    def import_(self, doc: Mapping, actor: str, mode: str = "merge", owner_rows: bool = False) -> dict:
        """Load an export, by `actor` (required): `merge` keeps the newer decision per key (the local one on a tie),
        `replace` makes the file's decisions the whole table. Imported by anyone but the owner, every row is the
        importer's. Imported by the owner, an agent's row keeps its agent; a row the file credits to the owner, or to
        no one, becomes the owner's only when the owner vouches for it with `owner_rows=True` (a file cannot be
        authenticated, so nothing in it alone makes a row the owner's); without it such a file is refused. A row's
        provenance follows its actor, never the file's `provenance` column, and a row whose `provenance` disagrees
        with its own `actor` (an edited export) is refused. One undoable step; a refused document applies nothing."""
        actor = _actor(actor)
        if not isinstance(doc, Mapping) or doc.get("format") != FORMAT:
            raise ValueError(f"not a node-curation export (expected format {FORMAT!r})")
        if int(doc.get("version", 0)) > VERSION:
            raise ValueError(f"export version {doc.get('version')} is newer than this build reads ({VERSION})")
        if mode not in ("merge", "replace"):
            raise ValueError("mode must be merge or replace")
        now = _now()
        incoming = {}
        for r in doc.get("decisions", []):
            if not isinstance(r, Mapping):
                raise ValueError(f"bad decision row: {r!r}"[:300])
            t = self._typed(r)
            said = t["actor"]
            if said is not None and (not isinstance(said, str) or not said.strip()):
                raise ValueError(f"decision row {t['target']!r}: actor {said!r} is not a name; nothing imported")
            if t["provenance"] is not None and t["provenance"] != provenance(said or actor):
                raise ValueError(f"decision row {t['target']!r}: provenance {t['provenance']!r} does not match its actor "
                                 f"{said or actor!r} (an edited export?); nothing imported")
            if actor == OWNER and (said or OWNER) == OWNER and not owner_rows:
                raise ValueError(f"decision row {t['target']!r}: the file credits it to the owner (or to no one); "
                                 "only the owner, vouching with owner_rows=True, makes an imported row the owner's; "
                                 "nothing imported")
            row = self._decision(t["target"], t["action"], (said or OWNER) if actor == OWNER else actor,
                                 t["site"], t["lon"], t["lat"], t["site_name"], t["area"], t["note"],
                                 {"method": t["prior_method"], "site": t["prior_site"], "lon": t["prior_lon"],
                                  "lat": t["prior_lat"]})
            row["decided_at"] = min(str(t["decided_at"] or now), now)
            incoming[_key(row)] = row
        counts = {"added": 0, "updated": 0, "unchanged": 0, "kept_newer": 0, "removed": 0}
        with self._locked():
            rows = self._rows()
            changes = []
            if mode == "replace":
                for k in [k for k in rows if k not in incoming]:
                    changes.append({"kind": "decision", "key": k, "before": rows.pop(k), "after": None})
                    counts["removed"] += 1
            for k, r in incoming.items():
                cur = rows.get(k)
                if cur == r:
                    counts["unchanged"] += 1
                    continue
                if cur and mode == "merge" and str(cur.get("decided_at") or "") >= str(r["decided_at"]):
                    counts["kept_newer"] += 1
                    continue
                counts["updated" if cur else "added"] += 1
                changes.append({"kind": "decision", "key": k, "before": cur, "after": r})
                rows[k] = r
            entry = self._append({"op": "import", "actor": actor, "mode": mode, "changes": changes})
            self._save_rows(rows)
        return {"journal": entry["id"], **counts}


def _key(r: Mapping) -> str:
    return f"{r['target']}#area" if r["action"] == "area" else r["target"]


def _invalid(r: Mapping) -> str | None:
    """Why a stored decision row cannot be applied, or None: an unknown action (actions are lower case, exactly as
    `ACTIONS`), no target, a placing row without its position (a match without its site), an area row without its
    area, or a provenance that is not its actor's."""
    a = r.get("action")
    if a not in ACTIONS:
        return f"target {r.get('target')!r}: action {a!r} is not one of {', '.join(ACTIONS)}"
    if not r.get("target"):
        return "no target"
    if a in PLACING and (r.get("lon") is None or r.get("lat") is None):
        return f"target {r['target']!r}: {a} needs a finite lon and lat"
    if a == "match" and r.get("site") is None:
        return f"target {r['target']!r}: match needs the site id"
    if a == "area" and not r.get("area"):
        return f"target {r['target']!r}: area needs the area id"
    if r.get("provenance") != provenance(r.get("actor")):
        return (f"target {r['target']!r}: provenance {r.get('provenance')!r} is not that of its actor "
                f"{r.get('actor')!r} ({provenance(r.get('actor'))})")
    return None


def _same(kind: str, cur, after) -> bool:
    if cur is None or after is None:
        return cur is None and after is None
    if kind == "deferred":
        return cur == after
    return all(cur.get(k) == after.get(k) for k in ("action", "decided_at", "actor", "provenance", "site", "lon", "lat", "area"))


# ---- applying decisions --------------------------------------------------------------------------------------------
def effective(decisions: Mapping[str, dict]) -> tuple[dict[str, Placement], dict[str, list], set[str], dict[str, str]]:
    """The decisions as the matcher takes them (curated > auto): the curated placements; the rejected sites (target →
    [(site, lon, lat)], barred from every automatic pass; (None, nan, nan) bars any); the rejected targets, which no
    automatic pass places; and the curated areas (target → area)."""
    placed, barred, held, areas = {}, {}, set(), {}
    for r in decisions.values():
        t = r["target"]
        if r["action"] not in ACTIONS:
            raise ValueError(f"decision on {t!r}: action {r['action']!r} is not one of {', '.join(ACTIONS)}")
        if r["action"] == "area":
            areas[t] = r["area"]
        elif r["action"] in PLACING and r["lon"] is not None and r["lat"] is not None:
            what = {"match": r.get("site_name") or f"site {r['site']}", "place": "placed on the map",
                    "not-in-source": "not in the source, placed on the map"}[r["action"]]
            ev = f"{r['provenance']} {str(r['decided_at'])[:10]}: {r['action']}, {what}" + (f" ({r['note']})" if r.get("note") else "")
            placed[t] = Placement(t, r["site"], float(r["lon"]), float(r["lat"]), "curated", "curated", ev,
                                  r["provenance"], r.get("site_name") or "")
        elif r["action"] == "reject":
            barred.setdefault(t, []).append((r["prior_site"], r["prior_lon"] if r["prior_lon"] is not None else math.nan,
                                             r["prior_lat"] if r["prior_lat"] is not None else math.nan))
            held.add(t)
    return placed, barred, held, areas


def orphans(decisions: Mapping[str, dict], targets: Iterable[str]) -> list[str]:
    """Decided targets the market no longer has (renamed at a model change, say): reported, never applied."""
    known = set(targets)
    return sorted({r["target"] for r in decisions.values()} - known)


def queue(store: CurationStore, targets: Iterable[str], placements: Mapping[str, Placement],
          suggestions: Mapping[str, list[dict]] | None = None, priority: Mapping[str, float] | None = None,
          status: str = "open", auto_methods: Iterable[str] | None = None, offset: int = 0, limit: int = 100) -> dict:
    """The review queue: every target that is unplaced, or placed automatically at low confidence, and every
    decided one. `status`: open (undecided, skipped ones last), decided, deferred or all. Sorted by `priority`
    (higher first: congestion hours, load, generation) within each group; each item carries its top suggestion
    (`Result.suggestions`, grouped by target)."""
    dec, dfr = store.decisions(), store.deferred()
    decided = {r["target"] for r in dec.values() if r["action"] != "area"}
    priority = priority or {}
    suggestions = suggestions or {}
    items = []
    for t in dict.fromkeys(targets):
        p = placements.get(t)
        reason = "unplaced" if p is None else ("low-confidence" if p.review == "auto" and p.confidence == "low"
                                               and (auto_methods is None or p.method in auto_methods) else "")
        if not reason and t not in decided:
            continue
        top = (suggestions.get(t) or [None])[0]
        items.append({"target": t, "reason": reason or "decided", "decided": t in decided, "deferred": t in dfr,
                      "priority": float(priority.get(t, 0.0)), "placed": p is not None,
                      "method": p.method if p else None, "confidence": p.confidence if p else None,
                      "suggestion": None if top is None else {k: top.get(k) for k in ("site", "site_name", "lon", "lat", "p",
                                                                                        "grade", "classes")}})
    counts = {"open": sum(not i["decided"] for i in items), "deferred": sum(not i["decided"] and i["deferred"] for i in items),
              "decided": sum(i["decided"] for i in items), "all": len(items)}
    if status == "open":
        items = [i for i in items if not i["decided"]]
    elif status == "decided":
        items = [i for i in items if i["decided"]]
    elif status == "deferred":
        items = [i for i in items if not i["decided"] and i["deferred"]]
    elif status != "all":
        raise ValueError("status must be open, decided, deferred or all")
    items.sort(key=lambda i: (i["deferred"], -i["priority"], i["target"]))
    return {"total": len(items), "offset": offset, "limit": limit, "status": status, "counts": counts,
            "items": items[offset: offset + limit]}


__all__ = ["ACTIONS", "PLACING", "COLUMNS", "FORMAT", "OWNER", "OWNER_CURATED", "AGENT_CURATED", "CURATION_ENV",
           "CurationStore", "market_root", "own_root", "curation_root", "provenance", "effective", "orphans", "queue"]
