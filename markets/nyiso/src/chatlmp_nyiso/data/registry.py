"""The name lists (snapshots, overwritten in place by NYISO, so only the copies you file keep their history): generators (P-19, with
PTID, zone, subzone and coordinates), load buses (P-20, one PTID per load bus), active transmission nodes (P-66) and the
subzone table (P-23, `tp.csv`).

| Product | File | Columns |
|---|---|---|
| `generators` | `generator.csv` (mis), `generatorname.csv` (oasis) | `Generator Name, Generator PTID, Aggregation PTID, Subzone, Zone, Latitude, Longitude, Active` |
| `load-names` | `load.csv` | `Load Name, PTID, Subzone, Zone` |
| `transmission-nodes` | `activetransmissionnodes.csv` | `Node Name, PTID, Subzone, Zone` (PTIDs quoted) |
| `subzones` | `tp.csv` | `Transmission Owner, Subzone, Zone` |

The list zone names (`N.Y.C.`, `CAPITL`, `HUD VL`) are the posted LBMP zone names. Names keep NYISO's spelling,
padding aside (one load name begins with a space). Coordinates are NYISO's own, blank where not posted.

**A generator PTID is not unique.** One PTID can be held by several named resources (aggregated DERs, for instance,
told apart by their `Aggregation PTID`). A generator is identified by its name; a repeated PTID is an `Issue`.
A repeated name, or a repeated PTID in the other lists, is an `AdapterError`.

`node_rows(records, day, source)` turns generators and transmission nodes into rows of the node registry's
`nodes.csv` (`chatlmp_markets.nodes.registry.NODE_COLUMNS`), dated from the snapshot's day: `id` is the PTID, `kind`
`gen` or `bus`, `area` `NYCA`. Station and kV are left for the matcher (`chatlmp_nyiso.nodes`) to fill from the names. Load buses are
not nodes of the registry; they are the members of the zones' load-weighted sets (`series.zone_load_buses.<zone>`).
A PTID held by several generators gives one node (the first active one, else the first). A PTID that is both a
generator and an active transmission node (real lists share some) gives one node, the generator's, which has the
coordinates. A generator the list marks inactive (`Active` N, with no active twin and not on the active
transmission-node list) ends on the list's day: it retired on or before it, and the row's `source` says so, so it is
never a live node on a later day.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from ._base import AdapterError, Issue, Table, file_name, integer, load, num, table


@dataclass(frozen=True, slots=True)
class GeneratorRecord:
    name: str
    ptid: int
    aggregation_ptid: int | None
    subzone: str
    zone: str
    lat: float | None
    lon: float | None
    active: bool | None


@dataclass(frozen=True, slots=True)
class BusRecord:
    """A load bus (P-20) or an active transmission node (P-66)."""

    name: str
    ptid: int
    subzone: str
    zone: str
    kind: str  # "load" or "node"


@dataclass(frozen=True, slots=True)
class SubzoneRecord:
    owner: str
    subzone: str
    zone: str


PRODUCTS = ("generators", "load-names", "transmission-nodes", "subzones")


def parse(product: str, source, *, name: str | None = None) -> Table:
    raw = load(source, name)
    recs: list = []
    if product == "generators":
        want = {"name": "Generator Name", "ptid": "Generator PTID", "sub": "Subzone", "zone": "Zone"}
        opt = {"agg": "Aggregation PTID", "lat": "Latitude", "lon": "Longitude", "active": "Active"}
        for rs in table(raw, want, opt):
            for li, f in rs.rows:
                w = f"{rs.member} line {li}"
                act = f.get("active", "").upper()
                recs.append(GeneratorRecord(f["name"], integer(f["ptid"], w), integer(f.get("agg", ""), w, blank=True),
                                            f["sub"], f["zone"], num(f.get("lat", ""), w, blank=True),
                                            num(f.get("lon", ""), w, blank=True),
                                            {"Y": True, "N": False}.get(act)))
    elif product in ("load-names", "transmission-nodes"):
        col = "Load Name" if product == "load-names" else "Node Name"
        for rs in table(raw, {"name": col, "ptid": "PTID", "sub": "Subzone", "zone": "Zone"}):
            for li, f in rs.rows:
                recs.append(BusRecord(f["name"], integer(f["ptid"], f"{rs.member} line {li}"), f["sub"], f["zone"],
                                      "load" if product == "load-names" else "node"))
    elif product == "subzones":
        for rs in table(raw, {"owner": "Transmission Owner", "sub": "Subzone", "zone": "Zone"}):
            recs.extend(SubzoneRecord(f["owner"], f["sub"], f["zone"]) for _, f in rs.rows)
        recs = list(dict.fromkeys(recs))  # a row repeated whole says nothing new: read once
    else:
        raise AdapterError(f"{product!r} is not a name-list product ({', '.join(PRODUCTS)})")
    issues: list[Issue] = []
    if product == "generators":
        by_ptid: dict[int, list[str]] = {}
        names: set[str] = set()
        for r in recs:
            if r.name in names:
                raise AdapterError(f"{raw.name}: generator {r.name!r} is listed twice")
            names.add(r.name)
            by_ptid.setdefault(r.ptid, []).append(r.name)
        issues = [Issue("repeated_ptid", f"PTID {k} is listed for {len(v)} generators: {', '.join(v)}", str(k))
                  for k, v in by_ptid.items() if len(v) > 1]
    else:
        seen: set = set()
        for r in recs:
            k = getattr(r, "ptid", None)
            if k is not None:
                if k in seen:
                    raise AdapterError(f"{raw.name}: PTID {k} is listed twice")
                seen.add(k)
    return Table(product, file_name(raw), tuple(recs), tuple(issues))


def node_rows(records, day: date, source: str) -> list[dict[str, str]]:
    """Rows of the node registry's `nodes.csv` from generator and transmission-node records, effective from `day`
    (the snapshot's day) with `source` the snapshot's file (or manifest) reference."""
    out = []
    records = list(records)
    active = {r.ptid for r in records if isinstance(r, GeneratorRecord) and r.active}
    generators = {r.ptid for r in records if isinstance(r, GeneratorRecord)}
    nodes = {r.ptid for r in records if isinstance(r, BusRecord) and r.kind == "node"}  # the active-node list
    used: set[int] = set()
    for r in records:
        end, note = "", ""
        if isinstance(r, GeneratorRecord):
            if r.ptid in used or (r.ptid in active and not r.active):
                continue
            used.add(r.ptid)
            kind, lon, lat = "gen", r.lon, r.lat
            # retired on or before the list's day, the last day it can be priced; a PTID the active transmission-node
            # list still names stays live (the row is the generator's for its coordinates)
            if r.active is False and r.ptid not in nodes:
                end, note = day.isoformat(), f"; inactive (Active N) on this list: retired on or before {day}"
        elif isinstance(r, BusRecord) and r.kind == "node":
            if r.ptid in generators:
                continue
            kind, lon, lat = "bus", None, None
        else:
            continue
        out.append({"id": str(r.ptid), "kind": kind, "name": r.name, "station": "", "kv": "", "area": "NYCA",
                    "owner": r.subzone, "lon": "" if lon is None else repr(lon), "lat": "" if lat is None else repr(lat),
                    "effective_from": day.isoformat(), "effective_to": end, "source": source + note})
    return out
