"""The adapters and the ladder on PJM's real files, when you have them.

Set `CHATLMP_PJM_REAL_SAMPLES` to a folder holding PJM's public model files you saved yourself (searched recursively,
so a folder of saved downloads works): `lmp-bus-model.xlsx`, `lmp-hub-definitions.xlsx`, `lmp-aggregate-definitions.xlsx`,
`lmp-interface-definitions.xlsx`, `pjm-contingency-list.xml`, a `*-network-model-update.xlsx` and a
`*contingencies*modeled*.csv` long-term FTR list. Unset, every test here skips and says so. A file that is missing skips
only the tests that need it.

The files stay outside the repository: nothing here copies one anywhere but a pytest temporary folder, and no count or
name read from them is written into this package.

Only checks that hold for any vintage of any file run here. Prices are not part of this: E0 and E1 here use invented
prices at the real pnode ids, which proves the joins and the weights, nothing about PJM's prices.
"""
from __future__ import annotations

import collections
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))

from conftest import PLUGINS, sandbox_env  # noqa: E402

from chatlmp_pjm import data  # noqa: E402
from chatlmp_pjm.backcast import runner  # noqa: E402
from chatlmp_pjm.backcast.provider import ARCHIVE_ENV, RESULTS_ENV, PjmData  # noqa: E402
from chatlmp_pjm.data import contingencies as ct, model_files as mf  # noqa: E402
from chatlmp_pjm.locations import location_of  # noqa: E402

REAL_ENV = "CHATLMP_PJM_REAL_SAMPLES"
FILES = {"bus": "lmp-bus-model.xlsx", "hub": "lmp-hub-definitions.xlsx", "agg": "lmp-aggregate-definitions.xlsx",
         "ifc": "lmp-interface-definitions.xlsx", "list": "pjm-contingency-list.xml", "update": "*-network-model-update.xlsx",
         "ftr": "*contingencies*modeled*.csv"}
ADAPTER = {"bus": "lmp-bus-model.xlsx", "hub": "lmp-hub-definitions.xlsx", "agg": "lmp-aggregate-definitions.xlsx",
           "ifc": "lmp-interface-definitions.xlsx", "list": "pjm-contingency-list.xml", "update": "network-model-update.xlsx",
           "ftr": "long-term-ftr-auction-contingencies-modeled.csv"}


def _folder() -> Path:
    v = os.environ.get(REAL_ENV, "").strip()
    if not v:
        pytest.skip(f"${REAL_ENV} is unset: point it at a folder of PJM's public model files (module docstring); they stay "
                    "outside the repository")
    p = Path(v)
    if not p.is_dir():
        pytest.skip(f"${REAL_ENV} is {v!r}, not a folder")
    return p


@pytest.fixture(scope="module")
def found() -> dict[str, Path]:
    root = _folder()
    out: dict[str, Path] = {}
    for key, pattern in FILES.items():
        hits = sorted(p for p in root.rglob(pattern) if p.is_file() and not p.name.startswith("."))
        if hits:
            out[key] = hits[0]
    return out


def _need(found: dict[str, Path], *keys: str) -> tuple[Path, ...]:
    missing = [FILES[k] for k in keys if k not in found]
    if missing:
        pytest.skip(f"${REAL_ENV} has no {', '.join(missing)}")
    return tuple(found[k] for k in keys)


@pytest.fixture(scope="module")
def parsed(found):
    cache: dict[str, data.Parsed] = {}

    def get(key: str) -> data.Parsed:
        if key not in cache:
            cache[key] = data.parse(ADAPTER[key], _need(found, key)[0])
        return cache[key]

    return get


def _filled_a_cells(path: Path) -> int:
    """How many cells of column A hold a value in the first sheet, read without the package's workbook reader."""
    with zipfile.ZipFile(path) as z:
        return len(re.findall(rb'<c r="A\d+"[^>]*><v>', z.read("xl/worksheets/sheet1.xml")))


# ---- the workbooks ------------------------------------------------------------------------------------------------
def test_bus_model_reads_every_row(found, parsed):
    path, = _need(found, "bus")
    p = parsed("bus")
    assert p.meta["as_of"] is not None
    assert len(p) == _filled_a_cells(path) - 2  # less the title and the header
    assert {b.type for b in p.records} <= {"LOAD", "GEN", "EHV"}
    no_kv = [b for b in p.records if b.voltage_kv is None]
    assert all(b.type == "EHV" for b in no_kv), "only EHV pricing points are published without a voltage"
    assert all("not in kV" in i for i in p.issues)


def test_hub_definitions_read_as_hubs_with_factors_summing_to_one(found, parsed):
    p = parsed("hub")
    day = p.meta["as_of"]
    assert day is not None and p.issues == ()
    by: dict[str, list] = collections.defaultdict(list)
    for m in p.records:
        by[location_of(m.aggregate, m.kind)].append(m)
    assert by and None not in by and all(k.startswith("hub.") for k in by), "every hub is found by its name and type"
    for loc, ms in by.items():
        assert abs(sum(m.factor for m in ms) - 1.0) < 1e-3, loc
    assert {m.kind for m in p.records} == {"HUB"}


def test_aggregate_definitions_read_as_zones_aggregates_and_interfaces(found, parsed):
    p = parsed("agg")
    day = p.meta["as_of"]
    assert day is not None and p.issues == ()
    ids = collections.defaultdict(set)
    for m in p.records:
        ids[m.kind].add((m.aggregate_id, m.aggregate))
    assert {m.factor for m in p.records} == {None}  # the file posts membership, no weights
    assert ids["ZONE"] and ids["INTERFACE"] and ids["AGGREGATE"]
    assert all(location_of(n, "ZONE") == f"zone.{n}" for _, n in ids["ZONE"])


def test_interface_definitions_read_as_weighted_interfaces(found, parsed):
    p = parsed("ifc")
    day = p.meta["as_of"]
    assert day is not None
    by = collections.defaultdict(list)
    for m in p.records:
        by[location_of(m.aggregate, m.kind)].append(m)
    assert by and all(k and k.startswith("interface.") for k in by)
    for loc, ms in by.items():
        assert abs(sum(m.factor for m in ms) - 1.0) < 1e-9, loc


def test_registry_builds_and_loads_from_the_real_files(found, parsed, tmp_path):
    from chatlmp_markets.nodes.registry import load

    bus = parsed("bus")
    rows = mf.registry_rows(bus, parsed("hub"), parsed("agg"), parsed("ifc"))
    mf.write_registry(rows, tmp_path)
    reg = load(tmp_path, market="pjm")
    day = bus.meta["as_of"]
    in_bus = {b.pnode_id for b in bus.records}
    member_ids = {m.bus_id for d in ("hub", "agg", "ifc") for m in parsed(d).records}
    assert member_ids - in_bus, "PJM's definitions name buses its bus model leaves out"
    assert {int(n["id"]) for n in rows["nodes"]} == in_bus | member_ids
    assert {n["id"] for n in rows["nodes"]} == {n.id for n in reg.nodes_on(day)}
    want = len({m.aggregate_id for m in parsed("agg").records}) + len({m.aggregate_id for m in parsed("hub").records})
    assert len(rows["aggregates"]) == want
    ifc = {m.aggregate_id for m in parsed("ifc").records}
    assert ifc and all(reg.has_aggregate(str(i)) for i in ifc)


def test_interfaces_agree_between_the_two_files(found, parsed):
    ifc, agg = parsed("ifc"), parsed("agg")
    weighted = {m.aggregate_id for m in ifc.records}
    for aid in weighted:
        assert {m.bus_id for m in ifc.records if m.aggregate_id == aid} == \
            {m.bus_id for m in agg.records if m.aggregate_id == aid and m.kind == "INTERFACE"}, aid


def test_model_update_is_read_whole_and_agrees_with_the_bus_model(found, parsed):
    path, = _need(found, "update")
    p = parsed("update")
    assert p.meta["as_of"] is not None and p.issues == ()
    with zipfile.ZipFile(path) as z:
        n_rows = len(re.findall(rb"<row[ >]", z.read("xl/worksheets/sheet1.xml")))
    assert 0 < len(p) < n_rows
    assert {c.section for c in p.records} <= {"buses_added", "buses_deleted", "buses_changed", "aggregates_added",
                                               "aggregates_deleted"}
    if "bus" in found and parsed("bus").meta["as_of"] == p.meta["as_of"]:
        ids = {b.pnode_id for b in parsed("bus").records}
        assert all(c.pnode_id in ids for c in p.records if c.section == "buses_added")
        assert all(c.pnode_id not in ids for c in p.records if c.section == "buses_deleted")
        assert all(c.to.pnode_id in ids for c in p.records if c.section == "buses_changed")


def test_ftr_list_reads_clean(found, parsed):
    path, = _need(found, "ftr")
    p = parsed("ftr")
    assert p.meta["posted"] is not None and p.issues == (), p.issues
    body = path.read_bytes()
    assert len(p) == sum(1 for line in body.splitlines()[2:] if line.strip())


# ---- the contingency list -----------------------------------------------------------------------------------------
def test_contingency_list_counts_and_shapes(found, parsed):
    path, = _need(found, "list")
    p = parsed("list")
    root = ET.parse(path).getroot()
    assert root.tag == "Contingencies" and p.issues == ()
    assert len(p) == sum(1 for _ in root.iter("Contingency"))
    assert sum(len(c.equipment) for c in p.records) == sum(1 for _ in root.iter("ContingencyEquipment"))
    equipment = [e for c in p.records for e in c.equipment]
    assert {e.type for e in equipment} <= set(ct.TYPES)
    assert all(re.fullmatch(r"\d+(\.\d+)? KV", e.voltage) for e in equipment), "b2 is one voltage, as '230 KV'"
    assert all(e.voltage_kv is not None for e in equipment) and all(e.station for e in equipment)
    assert p.meta["count"] == len(p) and 0 < p.meta["active"] <= len(p)


def test_contingency_edges_account_for_every_contingency(found, parsed):
    p = parsed("list")
    reasons = collections.Counter(ct.edge_reason(c) for c in p.records)
    edges = ct.station_edges(p)
    assert reasons[None] == len(edges) and sum(reasons.values()) == len(p)
    pairs, two = set(), 0
    for c in p.records:  # the loosest rule: one line, no transformer, two stations, active or not, at any kV
        lines = [e for e in c.equipment if e.type == "LN"]
        if len(lines) == 1 and not any(e.type == "XF" for e in c.equipment) and len(c.stations()) == 2:
            two += 1
            pairs.add((*sorted(c.stations()), lines[0].voltage_kv))
    assert {(a, b, kv) for a, b, kv, *_ in edges} <= pairs  # the package's rule is the stricter one
    out = collections.Counter(ct.edge_reason(c) for c in p.records
                              if len(c.stations()) == 2 and sum(e.type == "LN" for e in c.equipment) == 1
                              and not any(e.type == "XF" for e in c.equipment))
    assert out[None] == len(edges) and two - len(edges) == out["inactive"] + out["not_two_stations_at_the_line_kv"]


# ---- the ladder on the real definitions ----------------------------------------------------------------------------
def _folder_of(tmp: Path, found: dict[str, Path], *keys: str) -> Path:
    out = tmp / "real"
    out.mkdir()
    for k in keys:
        shutil.copy(found[k], out / ADAPTER[k])
    return out


def _invented_prices(path: Path, hub, ifc, day: dt.date, bump: tuple[int, float] | None = None) -> None:
    """A `da_hrl_lmps` file with a whole day of invented prices at the real member ids: every aggregate's published row
    is the weighted mean of its members, so E0's recompute should find it, whatever the real prices are. A whole day,
    because E0 fails a day it covers only in part (chatlmp-markets' coverage check)."""
    weights: dict[int, dict[int, float]] = collections.defaultdict(dict)
    for m in (*hub.records, *ifc.records):
        weights[m.aggregate_id][m.bus_id] = m.factor
    head = ("datetime_beginning_utc,datetime_beginning_ept,pnode_id,pnode_name,voltage,equipment,type,zone,"
            "system_energy_price_da,total_lmp_da,congestion_price_da,marginal_loss_price_da,row_is_current,version_nbr")
    lines = [head]
    assert 4 <= day.month <= 10, "the day is in EDT here (UTC = EPT + 4)"
    for h in range(24):
        b = dt.datetime(day.year, day.month, day.day, h)
        u = b + dt.timedelta(hours=4)
        utc = f"{u.month}/{u.day}/{u.year} {u.hour}:00:00"
        ept = f"{b.month}/{b.day}/{b.year} {b.hour}:00:00"
        energy = 30.0
        comps = {b: (round((b % 7) / 10, 2), round((b % 5) / 100, 2)) for w in weights.values() for b in w}

        def row(pid: int, kind: str, c: float, l: float, e: float = energy) -> str:
            return f"{utc},{ept},{pid},N{pid},,,{kind},,{e},{e + c + l:.6f},{c:.6f},{l:.6f},1,1"

        lines += [row(b, "LOAD", *v) for b, v in comps.items()]
        for aid, w in weights.items():
            total = sum(w.values())
            c = sum(comps[b][0] * f for b, f in w.items()) / total
            l = sum(comps[b][1] * f for b, f in w.items()) / total
            lines.append(row(aid, "HUB", c + (bump[1] if bump and bump[0] == aid else 0.0), l))
    path.write_text("\n".join(lines) + "\n")


def _report(found, parsed, tmp_path, bump=None):
    hub, ifc = parsed("hub"), parsed("ifc")
    root = _folder_of(tmp_path, found, "hub", "ifc")
    day = hub.meta["as_of"] + dt.timedelta(days=1)
    _invented_prices(root / "da_hrl_lmps.csv", hub, ifc, day, bump)
    data_ = PjmData(root)
    assert list(data_.price_days()) == [day]
    rep = runner.rung("E0", [day], data=data_)
    assert rep.days == [day], rep.without
    return rep.reports[day]


def test_e0_recomputes_every_hub_and_interface_from_the_real_definitions(found, parsed, tmp_path):
    _need(found, "hub", "ifc")
    e0 = _report(found, parsed, tmp_path)
    r = {a.id: a for a in e0.aggregates}
    assert len(r) == len({m.aggregate_id for m in (*parsed("hub").records, *parsed("ifc").records)})
    assert {a.status for a in r.values()} == {"ok"}, {k: a for k, a in r.items() if a.status != "ok"}
    assert e0.energy is not None and e0.ok, e0.summary()


def test_e0_on_the_real_definitions_catches_a_wrong_hub(found, parsed, tmp_path):
    _need(found, "hub", "ifc")
    first = parsed("hub").records[0]
    e0 = _report(found, parsed, tmp_path, bump=(first.aggregate_id, 1.0))
    assert {a.id: a.status for a in e0.aggregates}[location_of(first.aggregate, first.kind)] == "fail", e0.summary()


def test_e0_and_e1_say_why_when_the_folder_has_only_the_model_files(found, tmp_path):
    keys = tuple(k for k in ("bus", "hub", "agg", "ifc", "list") if k in found)
    if not keys:
        pytest.skip(f"${REAL_ENV} has no model files")
    d = PjmData(_folder_of(tmp_path, found, *keys))
    day = dt.date(2026, 9, 16)
    for r in ("E0", "E1", "E2"):
        rep = runner.rung(r, [day], data=d)
        assert rep.days == [] and rep.without and len(rep.frame) == 0, r
    assert "da_hrl_lmps is not among the PJM files" in d.no_data_reason("prices", day)


def test_contingency_graph_op_reads_the_real_list(found, parsed, tmp_path):
    _need(found, "list")
    root = _folder_of(tmp_path, found, "list")
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, **{ARCHIVE_ENV: str(root), RESULTS_ENV: str(tmp_path / "res")})
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", "pjm", "contingency-graph", "--limit", "5"],
                       capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL, timeout=180)
    assert p.returncode == 0, (p.stdout, p.stderr)
    out = json.loads(p.stdout)
    edges = ct.station_edges(parsed("list"))
    assert out["graph"]["edges_total"] == len(edges) and out["contingencies"]["total"] == len(parsed("list"))
    assert sum(out["graph"]["left_out"].values()) + len(edges) == len(parsed("list"))
