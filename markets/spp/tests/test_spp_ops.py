"""SPP's own ops and the generic `markets.*` ops with `--market spp`, held to the core's agent contract (the core's
tests/test_agent_contract.py and docs/agents.md, "Output conventions"), each run as its own process as an agent runs it."""
from __future__ import annotations

import csv
from datetime import date
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from conftest import PLUGINS, SANDBOX, sandbox_env

sys.path.insert(0, str(Path(__file__).parent / "hardening"))
import world  # noqa: E402

OPS = ["spp.areas", "spp.dc-ties", "spp.curves"]
DAY = "2026-11-07"
ROOT = SANDBOX / "ops-world"
FX = Path(__file__).parent / "fixtures" / "spp"


@pytest.fixture(scope="module")
def archive() -> Path:
    return world.build(ROOT)


def env(archive: Path | None, **extra) -> dict:
    out = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_DATA=str(SANDBOX / "ops-data"), **extra)
    if archive is not None:
        out["CHATLMP_SPP_FILES"] = str(archive)
    return out


def cli(e: dict, *args: str, timeout: float = 180) -> dict:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=e,
                       timeout=timeout, stdin=subprocess.DEVNULL)
    return {"argv": ["chatlmp", *args], "code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}


def probe(e: dict, code: str) -> dict:
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=e, timeout=180,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


def doc(rec: dict, code: int = 0) -> dict:
    where = " ".join(rec["argv"])
    assert rec["code"] == code, f"{where}: exit {rec['code']}\n{rec['stdout'][:1500]}\n{rec['stderr'][-1500:]}"
    assert "Traceback" not in rec["stderr"], rec["stderr"][-1500:]
    lines = [x for x in rec["stdout"].splitlines() if x.strip()]
    assert len(lines) == 1, f"{where}: {len(lines)} lines on stdout"
    return json.loads(lines[0])


@pytest.fixture(scope="module")
def declared(archive) -> dict:
    return probe(env(archive), r"""
import contextlib, io, json, shlex
from jsonschema import Draft202012Validator
from chatlmp.agent.cli import _rewrite, build_parser, main
from chatlmp.agent.mcp import Server, tool_def
from chatlmp.agent.ops import JobHandle, owner, registry
from chatlmp_markets import testing as kit
ops = {n: o for n, o in registry().items() if n.startswith(("spp.", "markets."))}
parser = build_parser()
out = {}
for n, o in ops.items():
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main([*n.split("."), "--help"])
    parsed = []
    for ex in o.examples:
        words = shlex.split(ex, comments=True)
        ns = parser.parse_args(_rewrite(words[1:]))
        parsed.append([words[0], ns._op])
    Draft202012Validator.check_schema(o.input_schema())
    Draft202012Validator.check_schema(o.output_schema())
    Draft202012Validator.check_schema(tool_def(o)["inputSchema"])
    out[n] = {"help_code": code, "help": buf.getvalue(), "examples": parsed, "next": o.next, "owner": owner(n),
              "side_effects": o.side_effects, "hash_extra": o.hash_extra is not None, "output": o.output is not None,
              "long": o.long, "contract": kit.check_op(o), "schema": o.output_schema()}
print(json.dumps({"ops": out, "mcp": [t["name"] for t in Server(None, all_tools=True).tool_list()]}))
""")


# ---- what the ops declare ----------------------------------------------------------------------------------------
def test_the_spp_ops_are_registered_by_the_spp_plugin(declared):
    assert {n for n in declared["ops"] if n.startswith("spp.")} == {*OPS, "spp.import"}
    assert {declared["ops"][n]["owner"] for n in [*OPS, "spp.import"]} == {"spp"}
    assert {"spp_areas", "spp_dc_ties", "spp_curves", "spp_import"} <= set(declared["mcp"])


def test_the_import_op_is_the_one_write_op_and_meets_the_contract(declared):
    d = declared["ops"]["spp.import"]
    assert not d["contract"] and d["side_effects"] is True and d["long"] is False and d["output"]
    assert d["help_code"] == 0 and d["examples"] and all(op == "spp.import" for _, op in d["examples"]) and d["next"]


@pytest.mark.parametrize("name", OPS)
def test_help_examples_and_next(declared, name):
    d = declared["ops"][name]
    assert d["help_code"] == 0 and "examples:\n" in d["help"] and "\nnext:\n" in d["help"], d["help"][:500]
    assert d["examples"] and all(w == "chatlmp" and op == name for w, op in d["examples"]), d["examples"]
    assert d["next"]


@pytest.mark.parametrize("name", OPS)
def test_each_op_meets_the_shared_contract(declared, name):
    d = declared["ops"][name]
    assert not d["contract"], (name, d["contract"])
    assert d["side_effects"] is False and d["long"] is False, name


READS = {"markets.decompose": {"market": "spp", "day": "2026-11-09"}, "markets.constraints": {"market": "spp", "day": "2026-11-09"},
         "markets.losses": {"market": "spp", "day": "2026-11-09"}, "markets.sf": {"market": "spp", "day": "2026-11-09"},
         "markets.params": {"market": "spp", "at": "2026-11-09"}, "markets.guide": {"market": "spp"}}

def test_every_read_of_spp_data_is_stamped_in_the_generic_ops_hash(archive):
    """A read `hash_extra` does not name would answer a changed file from the cache (the shared kit finds it by running both)."""
    got = probe(env(archive), f"""
import json
from chatlmp.agent.ops import get
from chatlmp_markets import testing as kit
print(json.dumps({{op: kit.uncovered_reads(get(op), inp, "spp") for op, inp in {READS!r}.items()}}))
""")
    assert not any(got.values()), got


# ---- the output contract --------------------------------------------------------------------------------------------
RUNS = {
    "spp.areas": ["spp", "areas", "--day", DAY],
    "spp.dc-ties": ["spp", "dc-ties", "--day", DAY],
    "spp.curves": ["spp", "curves", "--day", DAY, "--interval", "0"],
}


@pytest.mark.parametrize("name", OPS)
def test_each_op_keeps_the_output_contract(declared, archive, name):
    rec = cli(env(archive), *RUNS[name])
    assert rec["stderr"] == "", rec["stderr"][-2000:]
    d = doc(rec)
    Draft202012Validator(declared["ops"][name]["schema"]).validate(d)
    p = d["provenance"]
    assert d["command"] == name and p["tool"]["name"] == "chatlmp" and p["market"]["id"] == "spp" and p["run"]
    assert "inferred" in p and isinstance(p["inferred"], list)


# ---- known answers on the fixtures -------------------------------------------------------------------------------
def test_areas_are_two_with_two_mecs(archive):
    d = doc(cli(env(archive), "spp", "areas", "--day", "2026-11-09"))
    assert [a["id"] for a in d["areas"]] == ["SWPP", "SWPW"]
    assert d["areas"][0]["file_code"] == "SPP" and d["areas"][0]["reference"]["kind"] == "weights"
    assert d["ties"] == ["MILES_CITY", "STEGALL"] and d["transfer_limit_mw"] == 310.0
    assert {m["area"] for m in d["mec"]} == {"SWPP", "SWPW"} and all(m["intervals"] == 24 for m in d["mec"])
    assert d["mec_spread"]["abs_max"] > 0 and d["source"] == "da_lmp_by_location"
    assert d["provenance"]["terms"] and all("noncommercial" in t for t in d["provenance"]["terms"])
    assert any("LMP = MEC + MLC + MCC" in s for s in d["must_know"])


def test_before_spp_west_there_is_one_area(archive):
    d = doc(cli(env(archive), "spp", "areas", "--day", "2024-06-01"))
    assert [a["id"] for a in d["areas"]] == ["SWPP"] and d["ties"] == [] and d["transfer_limit_mw"] is None
    assert any("one balancing area" in n for n in d["notes"]) and d["mec"] is None


def test_the_dc_tie_catalogue_needs_no_files():
    d = doc(cli(env(None), "spp", "dc-ties", "--catalogue", "--day", DAY))
    by = {c["tie"]: c for c in d["catalogue"]}
    # no outage posting is kept: an out-of-market tie shows its nominal rating, and the status says so
    assert by["SIDNEY"]["in_market"] is False and by["SIDNEY"]["limit_mw"] == 200.0 and by["SIDNEY"]["posted_limit"] is False
    assert "DC-tie files" in by["SIDNEY"]["status"]
    assert by["MILES_CITY"]["in_market"] and by["MILES_CITY"]["limit_mw"] == 200.0 and by["STEGALL"]["limit_mw"] == 110.0
    assert d["transfer_limit_mw"] == 310.0 and d["flows"] is None and d["loss_curve"] == "not_public"


def _tie_truth(name: str, tie: str):
    with open(FX / name, newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["DC TIE NAME"] == tie]
    net: dict[str, float] = {}  # one row per direction: the MW is already signed east to west
    stamp = next(c for c in rows[0] if c in ("HOUR END", "INTERVAL END"))
    for r in rows:
        net[r[stamp]] = net.get(r[stamp], 0.0) + float(r["MW"])
    return rows, list(net.values())


def test_dc_tie_flows_are_the_files_read_independently(archive):
    d = doc(cli(env(archive), "spp", "dc-ties", "--day", DAY))
    assert d["process"] == "da" and d["days"] == [DAY]
    rows, signed = _tie_truth("DA-DC-TIEFLOW-20261107.csv", "STEGALL")
    got = next(f for f in d["flows"] if f["tie"] == "STEGALL")
    assert got["intervals"] == len(signed) and got["net_ew_mw"]["max"] == pytest.approx(max(signed))
    assert got["ew_intervals"] == sum(1 for v in signed if v > 0)
    assert got["shadow_price"]["nonzero_intervals"] == sum(1 for r in rows if float(r["SHADOW PRICE"]))
    rt = doc(cli(env(archive), "spp", "dc-ties", "--day", "2026-11-06", "--process", "rt", "--tie", "MILES_CITY"))
    assert [f["tie"] for f in rt["flows"]] == ["MILES_CITY"] and rt["provenance"]["read"]["flows"][0]["file"].startswith("RT-")


def test_the_or_curve_matches_its_rule(archive):
    """The invented fixture's curve (tests/fixtures/make_spp_fixtures.py): 80 MW at $275, 160 MW at $550, 1,200 MW at
    $1,100, BAA SPP; the prices are the Protocols' rule."""
    d = doc(cli(env(archive), "spp", "curves", "--day", DAY, "--interval", "0", "--product", "or", "--area", "SWPP"))
    c = d["curves"][0]
    assert d["interval"] == "2026-11-07T07:00:00+00:00" and c["product"] == "or" and c["area"] == "SWPP"
    assert [(p["mw"], p["price"]) for p in c["points"]] == [(80.0, 275.0), (160.0, 550.0), (1200.0, 1100.0)]
    assert c["rule"]["matches"] is True and c["rule"]["expected_prices"] == [275.0, 550.0, 1100.0]


def test_a_curve_off_its_rule_is_reported_not_hidden(archive, tmp_path):
    text = (FX / "SCARCITY-DEMAND-OR-20261107.csv").read_text().replace("1100.00", "1099.00")
    alt = tmp_path / "a"
    alt.mkdir()
    (alt / "SCARCITY-DEMAND-OR-20261107.csv").write_text(text)
    d = doc(cli(env(alt), "spp", "curves", "--product", "or", "--area", "SWPP"))
    assert d["curves"][0]["rule"]["matches"] is False


def test_every_curve_product_and_the_missing_ones(archive):
    d = doc(cli(env(archive), "spp", "curves", "--day", DAY, "--interval", "0"))
    assert {c["product"] for c in d["curves"]} == {"or", "regup", "regdn", "uncertainty", "ramp_up", "ramp_dn"}
    assert all(c["rule"]["checked"] is False for c in d["curves"] if c["product"] != "or")
    one = doc(cli(env(archive), "spp", "curves", "--day", DAY, "--product", "ramp_up"))
    assert one["curves"][0]["period"] is not None and one["missing"] == []


# ---- refusals ----------------------------------------------------------------------------------------------------
EXIT = {"usage": 2, "invalid_input": 2, "not_found": 3, "unavailable": 4}


def refused(rec: dict, code: str) -> dict:
    d = doc(rec, EXIT[code])
    err = d["error"]
    assert err["code"] == code and err["message"] and err["fix"], err
    return err


@pytest.mark.parametrize("args", [["spp", "dc-ties"], ["spp", "curves"]])
def test_no_archive_is_refused_with_the_reason(args):
    err = refused(cli(env(None), *args), "unavailable")
    assert "CHATLMP_SPP_FILES" in err["message"] and "<data root>/spp/files" in err["message"]
    assert "fetches none" in err["message"] and "download them yourself" in err["message"]
    assert "chatlmp spp import" in err["fix"] and err["details"]["needs"] == "$CHATLMP_SPP_FILES"


def test_the_generic_price_ops_also_name_the_archive():
    err = refused(cli(env(None), "markets", "decompose", "--market", "spp"), "unavailable")
    assert "CHATLMP_SPP_FILES" in err["message"] and "chatlmp spp import" in err["message"]
    bc = refused(cli(env(None), "markets", "backcast", "--market", "spp", "--rung", "E2"), "unavailable")
    assert "spp-fleet.csv" in bc["message"] and "CHATLMP_SPP_FILES" in bc["message"]


@pytest.mark.parametrize("args,code,says", [
    (["spp", "dc-ties", "--day", "2026-03-01"], "not_found", "no da DC-tie flow for 2026-03-01"),
    (["spp", "dc-ties", "--tie", "ERCOT_EAST", "--day", "2026-11-07"], "invalid_input", "no DC tie 'ERCOT_EAST'"),
    (["spp", "curves", "--day", "2026-03-01"], "not_found", "no scarcity curves for 2026-03-01"),
    (["spp", "curves", "--day", "2026-11-07", "--area", "MISO"], "invalid_input", "no balancing area 'MISO'"),
    (["spp", "curves", "--day", "2026-11-07", "--interval", "99"], "invalid_input", "outside the day"),
    (["spp", "curves", "--day", "2026-11-07", "--interval", "banana"], "invalid_input", "neither an ISO time"),
    (["spp", "curves", "--day", "2026-11-07", "--interval", "2026-11-07T07:00:00"], "invalid_input", "no time zone"),
    (["spp", "curves", "--day", "2026-11-07", "--interval", "2030-01-01T00:00:00Z"], "not_found", "no scarcity curve covers"),
    (["spp", "curves", "--day", "2026-11-07", "--interval=0001-01-01T00:00:00+23:59"], "invalid_input", "outside the range"),
    (["spp", "curves", "--day", "2026-11-07", "--interval=9999-12-31T23:59:59-23:59"], "invalid_input", "outside the range"),
    (["spp", "dc-ties", "--frobnicate", "1"], "usage", "unrecognized"),
])
def test_error_contract(archive, args, code, says):
    assert says in refused(cli(env(archive), *args), code)["message"]


@pytest.mark.parametrize("args", [["spp", "dc-ties"], ["spp", "curves"], ["markets", "decompose", "--market", "spp"]])
def test_an_empty_folder_is_refused_like_no_archive(tmp_path, args):
    err = refused(cli(env(tmp_path), *args), "unavailable")
    assert "CHATLMP_SPP_FILES" in err["message"] and "download" in err["message"] + err["fix"]


def _alone(tmp_path: Path, name: str, text: str | None = None) -> Path:
    (tmp_path / name).write_text(text if text is not None else (FX / name).read_text())
    return tmp_path


def test_prices_all_before_the_first_buildable_day_name_it(tmp_path):
    from chatlmp_spp.market import FIRST_BUILT

    err = refused(cli(env(_alone(tmp_path, "DA-LMP-SL-202611010100.csv")), "markets", "decompose", "--market", "spp"), "unavailable")
    assert FIRST_BUILT.isoformat() in err["message"] and "first day the market definition builds" in err["message"]


def test_without_a_hub_file_the_hub_list_is_unknown_and_the_op_says_so(tmp_path):
    """The package names no hub: without your Hub_Definitions.csv none is recomputed, and the result says why."""
    d = doc(cli(env(_alone(tmp_path, "DA-LMP-SL-202611070100.csv")), "markets", "decompose", "--market", "spp",
                "--day", "2026-11-07", "--limit", "3"))
    assert any("hub list unknown" in i for i in d.get("issues", [])), d.get("issues")


def test_a_broken_link_is_not_a_day(tmp_path):
    (tmp_path / "DA-DC-TIEFLOW-20261108.csv").symlink_to(tmp_path / "gone.csv")
    _alone(tmp_path, "DA-DC-TIEFLOW-20261107.csv")
    assert doc(cli(env(tmp_path), "spp", "dc-ties"))["days"] == ["2026-11-07"]


def test_a_file_deleted_mid_run_is_a_note_not_an_internal_error(archive):
    d = probe(env(archive), r"""
import json
from datetime import date
from chatlmp.agent.ops import Ctx, get, validate
from chatlmp_markets.data import data_for
files = data_for("spp").files()
real = files.at
files.at = lambda product, day: None if day == date(2026, 11, 9) and product == "spp.dc-tie-da" else real(product, day)
data_for("spp").files = lambda: files
out = get("spp.dc-ties").fn(validate(get("spp.dc-ties"), {"day": "2026-11-10", "days": 2}), Ctx())
print(json.dumps({"days": out["days"], "notes": out["notes"]}))
""")
    assert d["days"] == ["2026-11-10"] and any("disappeared" in n for n in d["notes"])


def _rows(name: str):
    return list(csv.reader((FX / name).read_text().splitlines()))


def _csv(rows) -> str:
    return "\r\n".join(",".join(r) for r in rows) + "\r\n"


def test_file_issues_reach_the_notes(tmp_path):
    rows = _rows("DA-DC-TIEFLOW-20261107.csv")
    _alone(tmp_path, "DA-DC-TIEFLOW-20261107.csv", _csv(rows + [rows[1]]))
    notes = doc(cli(env(tmp_path), "spp", "dc-ties"))["notes"]
    assert any("DA-DC-TIEFLOW-20261107.csv" in n and "issue" in n for n in notes), notes


def test_a_tie_in_the_files_but_not_the_tables_is_named(tmp_path):
    rows = [r if i == 0 or r[0] != "STEGALL" else ["NEW_TIE", *r[1:]] for i, r in enumerate(_rows("DA-DC-TIEFLOW-20261107.csv"))]
    _alone(tmp_path, "DA-DC-TIEFLOW-20261107.csv", _csv(rows))
    d = doc(cli(env(tmp_path), "spp", "dc-ties", "--tie", "NEW_TIE"))
    assert [f["tie"] for f in d["flows"]] == ["NEW_TIE"] and d["flows"][0]["at_limit_intervals"] is None
    assert any("not the tables" in n and "NEW_TIE" in n for n in d["notes"])


def test_a_missing_area_is_said_and_no_spread_is_invented(tmp_path):
    rows = _rows("DA-LMP-SL-202611070100.csv")
    baa = rows[0].index("BAA")
    _alone(tmp_path, "DA-LMP-SL-202611070100.csv", _csv([rows[0]] + [r for r in rows[1:] if r[baa] != "SWPW"]))
    d = doc(cli(env(tmp_path), "spp", "areas", "--day", DAY))
    assert [m["area"] for m in d["mec"]] == ["SWPP"] and d["mec_spread"] is None
    assert any("no rows for SWPW" in n for n in d["notes"])


def test_a_product_absent_from_a_file_it_shares_says_so(tmp_path):
    rows = [r for r in _rows("SCARCITY-DEMAND-RAMPUP-RAMPDN-20261107.csv")]
    product = rows[0].index("Product")
    _alone(tmp_path, "SCARCITY-DEMAND-RAMPUP-RAMPDN-20261107.csv", _csv([rows[0]] + [r for r in rows[1:] if r[product] == "RAMPUP"]))
    d = doc(cli(env(tmp_path), "spp", "curves", "--product", "ramp_dn"))
    assert d["curves"] == [] and "has no rows for ramp_dn" in d["missing"][0]["reason"]


def test_terms_name_only_the_files_read(tmp_path):
    _alone(tmp_path, "SCARCITY-DEMAND-OR-20261107.csv")
    d = doc(cli(env(tmp_path), "spp", "curves"))
    assert len(d["provenance"]["terms"]) == 1 and d["provenance"]["terms"][0].startswith("spp-portal.or:")


def test_a_day_before_the_ties_joined_says_so_not_a_recorder_gap(archive):
    fix = refused(cli(env(archive), "spp", "dc-ties", "--day", "2026-03-01"), "not_found")["fix"]
    assert "joined the market on 2026-04-01" in fix and "recorder gap" not in fix


def test_no_tie_carries_a_posted_limit(archive):
    """The tables keep no operational outage posting: every tie's limit is its nominal rating on every day."""
    for day in (DAY, "2027-05-02"):
        d = doc(cli(env(None), "spp", "dc-ties", "--catalogue", "--day", day))
        assert not any(c["posted_limit"] for c in d["catalogue"]) and not any("posted" in c["status"] for c in d["catalogue"])


def test_a_tie_catalogue_before_the_west_joined_is_refused(archive):
    err = refused(cli(env(archive), "spp", "dc-ties", "--catalogue", "--day", "2025-01-01"), "unavailable")
    assert "West DC Tie" in err["message"] and "never backdated" in err["fix"]


def test_a_bad_archive_file_is_refused_by_name_not_an_internal_error(archive, tmp_path):
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "SCARCITY-DEMAND-OR-20261107.csv").write_text("not,a,curve\n1,2,3\n")
    err = refused(cli(env(bad), "spp", "curves", "--product", "or"), "unavailable")
    assert "SCARCITY-DEMAND-OR-20261107.csv" in err["message"] and err["details"]["file"]


# ---- cancellation, hashing, the route ---------------------------------------------------------------------------------
def test_a_cancelled_op_is_partial(archive):
    d = probe(env(archive), r"""
import json
from chatlmp.agent.ops import Ctx, get, validate
def after(n):
    calls = [0]
    def c():
        calls[0] += 1
        return calls[0] > n
    return c
ties = get("spp.dc-ties").fn(validate(get("spp.dc-ties"), {"day": "2026-11-10", "days": 4}), Ctx(cancelled=after(1)))
curves = get("spp.curves").fn(validate(get("spp.curves"), {"day": "2026-11-07"}), Ctx(cancelled=after(2)))
areas = get("spp.areas").fn(validate(get("spp.areas"), {"day": "2026-11-09"}), Ctx(cancelled=after(0)))
print(json.dumps({"ties": [ties["partial"], ties["days"]], "curves": [curves["partial"], [c["product"] for c in curves["curves"]]],
                  "areas": [areas["partial"], areas["mec"]]}))
""")
    assert d["areas"] == [True, None]
    assert d["ties"] == [True, ["2026-11-07"]]
    assert d["curves"][0] is True and {"or", "regup"} >= set(d["curves"][1]) and d["curves"][1]


def run_hash(e, *args) -> str:
    return doc(cli(e, *args))["provenance"]["run"]


def test_the_run_hash_follows_the_day_and_every_vintage_read(archive):
    e = env(archive)
    assert run_hash(e, "spp", "curves", "--day", DAY, "--interval", "0") == run_hash(e, "spp", "curves", "--day", DAY, "--interval", "0")
    assert run_hash(e, "spp", "dc-ties", "--day", "2026-11-09") != run_hash(e, "spp", "dc-ties", "--day", "2026-11-10")
    f = archive / "extra" / "SCARCITY-DEMAND-OR-20261107.csv"
    before = run_hash(e, "spp", "curves", "--day", DAY, "--interval", "0")
    os.utime(f, (f.stat().st_atime, f.stat().st_mtime + 5))
    assert run_hash(e, "spp", "curves", "--day", DAY, "--interval", "0") != before
    d = archive / "extra" / "DA-DC-TIEFLOW-20261107.csv"
    before = run_hash(e, "spp", "dc-ties", "--day", DAY)
    os.utime(d, (d.stat().st_atime, d.stat().st_mtime + 5))
    assert run_hash(e, "spp", "dc-ties", "--day", DAY) != before


def test_the_generic_constraints_hash_names_the_m2m_list(archive):
    """Which flowgates are market-to-market decides each row's penalty class, so the list is a vintage the op read."""
    e = env(archive)
    m2m = sorted(archive.rglob("M2M-Current-Flowgate-List-*"))[0]
    before = run_hash(e, "markets", "constraints", "--market", "spp", "--day", "2026-11-09")
    os.utime(m2m, (m2m.stat().st_atime, m2m.stat().st_mtime + 5))
    assert run_hash(e, "markets", "constraints", "--market", "spp", "--day", "2026-11-09") != before


def test_the_route_serves_only_spp_ops(archive):
    d = probe(env(archive), r"""
import json
from chatlmp_spp.api import run, router
routes = sorted(r.path for r in router.routes)
ok = run("spp.dc-ties", {"catalogue": True, "day": "2026-11-07"})
short = run("dc-ties", {"catalogue": True, "day": "2026-11-07"})
other = run("markets.list", {})
bad = run("spp.dc-ties", {"frobnicate": 1})
shape = run("spp.dc-ties", ["not", "an", "object"])
print(json.dumps({"routes": routes, "codes": [ok[0], short[0], other[0], bad[0], shape[0]], "err": bad[1]["error"]["code"],
                  "shape": shape[1]["error"]["code"]}))
""")
    assert d["routes"] == ["/api/spp/op/{name}"] and d["codes"] == [200, 200, 404, 400, 400] and d["err"] == "invalid_input"
    assert d["shape"] == "invalid_input"


def test_an_expected_refusal_answers_200_with_its_error_and_others_keep_their_status(archive):
    """A browser logs every 4xx as a console error, and the view shows these refusals on ordinary days."""
    code = r"""
import json
from chatlmp_spp.api import run
s, doc = run("spp.curves", {"day": "2026-03-01"})
bad, bad_doc = run("spp.curves", {"day": "2026-11-07", "area": "MISO"})
print(json.dumps({"status": s, "error": doc["error"]["code"], "bad": bad, "bad_error": bad_doc["error"]["code"]}))
"""
    assert probe(env(archive), code) == {"status": 200, "error": "not_found", "bad": 400, "bad_error": "invalid_input"}
    assert probe(env(None), code)["status"] == 200 and probe(env(None), code)["error"] == "unavailable"


def test_the_interval_the_reserves_card_sends_is_one_the_op_takes(archive):
    """The card sent the number 0 and every day answered 400; `spp.curves` takes a string."""
    source = (Path(__file__).parents[1] / "frontend-ext" / "sections.tsx").read_text()
    sent = re.search(r"'spp\.curves', \{ day: day\(\), interval: ('[^']*'|\d+) \}", source).group(1)
    assert sent == "'0'"
    d = probe(env(archive), r"""
import json
from chatlmp_spp.api import run
sent, doc = run("spp.curves", {"day": "2026-11-07", "interval": "0"})
number, other = run("spp.curves", {"day": "2026-11-07", "interval": 0})
print(json.dumps({"sent": sent, "curves": len(doc["curves"]), "number": number, "same": other == doc}))
""")
    assert d["sent"] == 200 and d["curves"] > 0
    # the core's input models now read a number as its text (`coerce_numbers_to_str`), so 0 is the same request as "0"
    assert d["number"] == 200 and d["same"]


@pytest.mark.parametrize("args", [["spp", "areas", "--day", DAY], ["spp", "curves", "--day", DAY],
                                  ["spp", "dc-ties", "--catalogue", "--day", DAY]], ids=OPS)
def test_each_op_says_what_currency_its_money_is_in(archive, args):
    assert doc(cli(env(archive), *args))["currency"] == "USD"


# ---- the generic ops with --market spp ----------------------------------------------------------------------------
GENERIC = {
    "markets.list": ["markets", "list", "--market", "spp"],
    "markets.decompose": ["markets", "decompose", "--market", "spp", "--day", "2026-11-09", "--limit", "5"],
    "markets.constraints": ["markets", "constraints", "--market", "spp", "--day", "2026-11-09"],
    "markets.losses": ["markets", "losses", "--market", "spp", "--day", "2026-11-09", "--limit", "10"],
    "markets.sf": ["markets", "sf", "--market", "spp", "--day", "2026-11-09", "--limit", "3"],
    "markets.params": ["markets", "params", "--market", "spp", "--prefix", "dc_tie.", "--limit", "5"],
    "markets.backcast": ["markets", "backcast", "--market", "spp", "--rung", "E0", "--days", "1", "--wait-s", "300"],
}


@pytest.mark.parametrize("name", sorted(GENERIC))
def test_the_generic_ops_answer_for_spp(declared, archive, name):
    rec = cli(env(archive), *GENERIC[name])
    assert rec["stderr"] == "", rec["stderr"][-2000:]
    d = doc(rec)
    Draft202012Validator(declared["ops"][name]["schema"]).validate(d)
    assert d["command"] == name and d["provenance"]["tool"]["name"] == "chatlmp"


def test_a_generic_result_names_the_terms_of_the_spp_files_it_read(archive):
    """`SppData.terms`: the codes a `spp.*` result names for the same portal files; none over the parameter tables."""
    from chatlmp_spp import files as F

    cons = doc(cli(env(archive), *GENERIC["markets.constraints"]))["provenance"]["terms"]
    assert sorted(cons) == sorted([F.terms_code("spp.da-bc"), F.terms_code("spp.m2m-flowgates")]), cons
    prices = doc(cli(env(archive), "markets", "decompose", "--market", "spp", "--day", "2026-11-09", "--source",
                     "rtbm_lmp_by_location", "--limit", "1"))["provenance"]["terms"]
    assert sorted(prices) == sorted(F.terms_code(p) for p in ("spp.rtbm-lmp-sl", "spp.rtbm-lmp-bus", "spp.rtbm-bc",
                                                              "spp.m2m-flowgates")), prices
    assert doc(cli(env(archive), *GENERIC["markets.params"]))["provenance"]["terms"] == []


def test_a_generic_result_carries_spps_citation_at_the_top(archive):
    """`SppData.credit`: the citation SPP's terms ask for leads every `markets.*` result on SPP, where table output
    shows it too."""
    from chatlmp_spp import files as F

    for name in ("markets.constraints", "markets.params"):
        assert doc(cli(env(archive), *GENERIC[name]))["credit"] == F.CREDIT, name
    table = cli(env(archive), *GENERIC["markets.params"], "--format", "table")
    assert table["code"] == 0 and F.CREDIT in table["stdout"], table["stdout"][-2000:]


def test_generic_nodes_refuses_until_the_registry_is_built(archive):
    err = refused(cli(env(archive), "markets", "nodes", "--market", "spp"), "unavailable")
    assert "node registry" in err["message"]


def test_generic_params_before_the_first_buildable_day_answers(archive):
    """It once exited 1 (internal): MARKET_ON failed on a day the tables cannot build."""
    d = doc(cli(env(archive), "markets", "params", "--market", "spp", "--at", "2022-06-01", "--prefix", "penalty.vrl.operating",
                "--limit", "20"))
    assert d["at"] == "2022-06-01" and d["keys"] >= 1
    assert any(p["value"] != 1500 for p in d["params"]), d["params"]  # the graduated VRL before 2023-06-01


def test_first_built_is_held_to_the_tables():
    from datetime import date

    from chatlmp_spp.market import FIRST_BUILT, build
    from chatlmp_spp.tables import MissingParam

    build(FIRST_BUILT)
    with pytest.raises((MissingParam, ValueError)):
        build(date(FIRST_BUILT.year, FIRST_BUILT.month, FIRST_BUILT.day - 1))


def test_examples_are_runnable_by_their_own_words(declared):
    for name in OPS:
        for ex in [e for e in json.loads(json.dumps(declared["ops"][name]["examples"]))]:
            assert ex[0] == "chatlmp"
    assert all("--" not in shlex.split(n)[1] for n in declared["ops"]["spp.areas"]["next"])


# ---- what the engine's hooks carry (`MarketData.notes`, `next_steps`, `no_data_reason`; several sources; findings) ----------
WDAY = "2026-11-09"  # a day of `world`'s archive
SOURCES = ("da_lmp_by_location", "da_lmp_by_bus", "rtbm_lmp_by_location", "rtbm_lmp_by_bus")


@pytest.mark.parametrize("name,fact", [("markets.decompose", "two_areas"), ("markets.constraints", "vrl"), ("markets.params", "transfer")])
def test_a_generic_op_states_spps_notes_in_its_help(declared, name, fact):
    from chatlmp_spp.commands import facts

    assert "For spp:" in declared["ops"][name]["help"] and facts.FACT[fact][:40] in " ".join(declared["ops"][name]["help"].split())


def test_generic_ops_carry_spps_next_steps(declared):
    from chatlmp_spp.commands import facts

    for name, steps in facts.OP_NEXT.items():
        assert any(n.startswith("for spp: ") for n in declared["ops"][name]["next"]), (name, declared["ops"][name]["next"])
        assert len(steps) >= 1


def test_every_generic_op_note_is_a_statement_or_named_extra():
    from chatlmp_spp.commands import facts

    assert all(k in facts.FACT for keys in facts.OP_NOTES.values() for k in keys)
    assert facts.notes_for("markets.guide") == facts.statements() and facts.notes_for("markets.nosuch") == []


def test_a_result_carries_spps_notes_in_full(archive):
    from chatlmp_spp.commands import facts

    d = doc(cli(env(archive), "markets", "decompose", "--market", "spp", "--day", WDAY))
    assert d["market_notes"] == facts.notes_for("markets.decompose")


def test_every_result_read_from_spp_files_cites_spp(archive):
    """SPP's terms allow copying "with appropriate citation": a `spp.*` result carries it at its top level (`credit`,
    which table output shows) and in `provenance.credit`; a generic `markets.*` result at its top level and as its last
    market note."""
    from chatlmp_spp import files as F
    from chatlmp_spp.commands import facts

    assert facts.CREDIT_NOTE.startswith(F.CREDIT)
    for args in (("spp", "areas", "--day", WDAY), ("spp", "dc-ties", "--day", WDAY), ("spp", "dc-ties", "--catalogue"),
                 tuple(RUNS["spp.curves"])):
        d = doc(cli(env(archive), *args))
        assert d["credit"] == d["provenance"]["credit"] == F.CREDIT, args
        table = cli(env(archive), *args, "--format", "table")
        assert table["code"] == 0 and "Southwest Power Pool" in table["stdout"], (args, table["stdout"][-800:])
    for args in (("markets", "decompose", "--market", "spp", "--day", WDAY),
                 ("markets", "constraints", "--market", "spp", "--day", WDAY)):
        d = doc(cli(env(archive), *args))
        assert d["credit"] == F.CREDIT and d["market_notes"][-1] == facts.CREDIT_NOTE, args


@pytest.mark.parametrize("source", SOURCES)
def test_the_generic_ops_read_all_four_sources(archive, source):
    d = doc(cli(env(archive), "markets", "decompose", "--market", "spp", "--day", WDAY, "--source", source))
    assert d["source"] == source and d["issues"] == [], d["issues"]


def test_a_call_with_no_source_reads_the_default(archive):
    assert doc(cli(env(archive), "markets", "decompose", "--market", "spp", "--day", WDAY))["source"] == "da_lmp_by_location"
    listing = doc(cli(env(archive), "markets", "list", "--market", "spp"))["markets"][0]
    assert listing["default_source"] == "da_lmp_by_location" and set(listing["price_sources"]) == set(SOURCES)


def test_hub_bars_stay_on_the_default_source():
    from chatlmp_markets.backcast.e0 import source_entries

    from chatlmp_spp.market import on

    e0 = next(r for r in on(date(2026, 11, 7)).ladder if r.id == "E0")
    extras = [s for s in source_entries(e0) if s["source"] != "da_lmp_by_location"]
    assert len(extras) == 3 and all(set(s["bars"]) == {"identity", "energy"} for s in extras)
    # no hub bar ships: the hubs are recomputed and reported only (backcast/ladder.py), never a figure from real files
    assert not any(k.startswith("aggregate:") for k in e0.config["bars"])


def test_real_time_constraints_come_from_the_real_time_file(tmp_path):
    """A real-time source must not be scored against day-ahead constraints."""
    from chatlmp_spp.backcast.data import SppData

    d = date(2026, 11, 7)
    _alone(tmp_path, "RTBM-DAILY-BC-20261107.csv")
    data = SppData(tmp_path)
    assert data.constraints(d, "rtbm_lmp_by_location") is not None and data.constraints(d, "da_lmp_by_location") is None
    assert data.vintage("constraints", d, "rtbm_lmp_by_location")[0]["file"] == "RTBM-DAILY-BC-20261107.csv"


def test_every_source_read_is_stamped(archive):
    got = probe(env(archive), f"""
import json
from chatlmp.agent.ops import get
from chatlmp_markets import testing as kit
print(json.dumps([kit.uncovered_reads(get(op), {{"market": "spp", "day": "2026-11-09", "source": s}}, "spp")
                  for s in {list(SOURCES)!r} for op in ("markets.decompose", "markets.sf")]))
""")
    assert not any(got), got


def test_market_to_market_rows_are_counted(archive):
    d = doc(cli(env(archive), "markets", "constraints", "--market", "spp", "--day", WDAY))
    assert isinstance(d["m2m_rows"], int), d


def test_file_findings_reach_a_generic_result(tmp_path):
    rows = _rows("DA-LMP-SL-202611070100.csv")
    _alone(tmp_path, "DA-LMP-SL-202611070100.csv", _csv(rows + [rows[1]]))
    d = doc(cli(env(tmp_path), "markets", "decompose", "--market", "spp", "--day", DAY))
    assert any("DA-LMP-SL-202611070100.csv" in i and "issue" in i for i in d["issues"]), d["issues"]


def test_constraint_findings_reach_a_generic_result(tmp_path):
    rows = _rows("DA-BC-202611070100.csv")
    local = rows[0].index("Interval")
    rows[1][local] = "11/07/2026 13:00:00"  # the local clock no longer agrees with the row's GMT column
    _alone(tmp_path, "DA-BC-202611070100.csv", _csv(rows))
    _alone(tmp_path, "DA-LMP-SL-202611070100.csv")
    d = doc(cli(env(tmp_path), "markets", "constraints", "--market", "spp", "--day", DAY))
    assert any("DA-BC-202611070100.csv" in i and "issue" in i for i in d["issues"]), d["issues"]


def test_a_day_below_the_floor_is_named_when_files_straddle_it(tmp_path):
    _alone(tmp_path, "DA-LMP-SL-202611010100.csv")
    _alone(tmp_path, "DA-LMP-SL-202611070100.csv")
    from chatlmp_spp.market import FIRST_BUILT

    err = refused(cli(env(tmp_path), "markets", "decompose", "--market", "spp", "--day", "2026-11-01"), "not_found")
    assert FIRST_BUILT.isoformat() in err["message"] and "first day the market definition builds" in err["message"]
    assert err["details"]["reason"]


def test_the_market_gives_its_own_no_data_reason_and_no_other(tmp_path):
    from chatlmp_spp.backcast.data import ROOT_ENV, SppData

    assert ROOT_ENV in SppData(tmp_path).no_data_reason("prices")
    assert "node registry" in SppData(tmp_path).no_data_reason("nodes_dir")
    assert SppData(tmp_path).no_data_reason("params_dir") is None
    _alone(tmp_path, "DA-LMP-SL-202611070100.csv")
    assert SppData(tmp_path).no_data_reason("prices", date(2026, 11, 8)) is None  # one missing day keeps the shared wording
