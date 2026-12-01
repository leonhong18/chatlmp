"""NYISO's ops, `nyiso.proxy`, `nyiso.cts` and `nyiso.import`, and the generic `markets.*` ops with `--market nyiso`, held
to the agent contract (docs/agents.md in the core, "Output conventions"), on a synthetic archive (`fixtures.agent_world`).

Every call runs as its own CLI process with the sandbox environment, as an agent runs it: exit code, one JSON document,
the op's own output schema, the error block on a refusal. Nothing contacts a host.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import shutil
import subprocess
import sys
import zipfile

import pytest
from conftest import PLUGINS, sandbox_env
from jsonschema import Draft202012Validator

from chatlmp_nyiso import data as nyiso_data, files as nyiso_files
from chatlmp_nyiso.backcast import provider as prov
from chatlmp_nyiso.commands import facts
from fixtures import agent_world as A

D0, D1 = A.DAYS
OPS = ["nyiso.proxy", "nyiso.cts", "nyiso.import"]
EXIT = {"usage": 2, "invalid_input": 2, "not_found": 3, "unavailable": 4, "cancelled": 7, "refused": 8}


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    return A.build(tmp_path_factory.mktemp("nyiso-archive"))


@pytest.fixture
def env(world, tmp_path):
    return sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_NYISO_ARCHIVE=str(world.root),
                       CHATLMP_DATA=str(tmp_path / "data"), CHATLMP_AGENT_DATA=str(tmp_path / "agent"))


def cli(env: dict, *args: str, timeout: float = 300) -> dict:
    p = subprocess.run([sys.executable, "-m", "chatlmp.agent.cli", *args], capture_output=True, text=True, env=env,
                       timeout=timeout, stdin=subprocess.DEVNULL)
    return {"argv": ["chatlmp", *args], "code": p.returncode, "stdout": p.stdout, "stderr": p.stderr}


def _reject(token):
    raise ValueError(f"{token} is not JSON")


def document(rec: dict) -> dict:
    lines = [x for x in rec["stdout"].splitlines() if x.strip()]
    assert len(lines) == 1, f"{rec['argv']}: {len(lines)} lines on stdout:\n{rec['stdout'][:2000]}\n{rec['stderr'][-2000:]}"
    return json.loads(lines[0], parse_constant=_reject)


def check(rec: dict, schema: dict | None = None) -> dict:
    where = " ".join(rec["argv"])
    assert rec["code"] == 0, f"{where}: exit {rec['code']}\n{rec['stdout'][:2000]}\n{rec['stderr'][-2000:]}"
    assert rec["stderr"] == "", f"{where}: stderr is not empty:\n{rec['stderr'][-2000:]}"
    doc = document(rec)
    if schema is not None:
        Draft202012Validator(schema).validate(doc)
    assert isinstance(doc.get("provenance"), dict) and doc["provenance"]["tool"]["name"] == "chatlmp", where
    return doc


def check_error(rec: dict, code: str) -> dict:
    where = " ".join(rec["argv"])
    assert rec["code"] == EXIT[code], f"{where}: exit {rec['code']}, expected {EXIT[code]}\n{rec['stdout'][:2000]}"
    assert not re.search(r"Warning|Traceback", rec["stderr"]), f"{where}: {rec['stderr'][-2000:]}"
    doc = document(rec)
    err = doc["error"]
    assert err["code"] == code and err["message"], where
    assert isinstance(err.get("fix"), str) and err["fix"], f"{where}: no fix"
    return err


def probe(env: dict, code: str, timeout: float = 300) -> dict:
    p = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=timeout,
                       stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-3000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def declared(world, tmp_path_factory) -> dict:
    d = tmp_path_factory.mktemp("declared")
    env = sandbox_env(CHATLMP_PLUGINS=PLUGINS, CHATLMP_NYISO_ARCHIVE=str(world.root), CHATLMP_DATA=str(d / "data"),
                      CHATLMP_AGENT_DATA=str(d / "agent"))
    return probe(env, r"""
import json, io, contextlib
from jsonschema import Draft202012Validator
from chatlmp.agent.cli import main
from chatlmp.agent.ops import JobHandle, owner, registry
from chatlmp.agent.mcp import Server, tool_def
from chatlmp_markets import testing as kit
ops = {n: o for n, o in registry().items() if n.startswith("nyiso.")}
out = {}
for n, o in ops.items():
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = main([*n.split("."), "--help"])
    Draft202012Validator.check_schema(o.input_schema())
    Draft202012Validator.check_schema(o.output_schema())
    t = tool_def(o)
    Draft202012Validator.check_schema(t["inputSchema"]); Draft202012Validator.check_schema(t["outputSchema"])
    out[n] = {"help_code": code, "help": buf.getvalue(), "contract": kit.check_op(o), "owner": owner(n),
              "side_effects": o.side_effects, "long": o.long, "group": o.group, "schema": o.output_schema(),
              "result_schema": o.output.model_json_schema()}
buf = io.StringIO()
with contextlib.redirect_stdout(buf):
    main(["--help"])
listed = [t["name"] for t in Server(None, all_tools=True).tool_list()]
print(json.dumps({"ops": out, "top_help": buf.getvalue(), "mcp": listed, "handle": JobHandle.model_json_schema()}))
""")


def test_the_three_ops_are_registered_by_the_nyiso_plugin(declared):
    assert sorted(declared["ops"]) == sorted(OPS)
    assert {d["owner"] for d in declared["ops"].values()} == {"nyiso"}
    assert {"nyiso_proxy", "nyiso_cts", "nyiso_import"} <= set(declared["mcp"])
    assert len(declared["top_help"].rstrip("\n").splitlines()) <= 80


@pytest.mark.parametrize("name", OPS)
def test_the_agent_contract(declared, name):
    """The shared kit's contract: examples that parse to the op, next steps, an output model, strict inputs, a hash_extra,
    `partial` on a long op, no bare file pointer in its help."""
    d = declared["ops"][name]
    assert d["contract"] == [], d["contract"]
    assert d["help_code"] == 0 and "examples:\n" in d["help"] and "\nnext:\n" in d["help"], d["help"]
    if name == "nyiso.import":  # it copies the user's files: a write beyond its result, never swept, never a job
        assert not d["long"] and d["side_effects"] is True, name
        return
    assert d["long"] and d["side_effects"] is False, f"{name}: a job that writes nothing beyond its result"


def out_of(rec):
    return document(rec)


CALLS = {
    "proxy-da": ("nyiso", "proxy", "--start", D0.isoformat(), "--days", "2"),
    "proxy-rt": ("nyiso", "proxy", "--process", "rt", "--start", D0.isoformat(), "--limit", "2"),
    "proxy-area": ("nyiso", "proxy", "--area", "PJM", "--process", "rt"),
    "cts-status": ("nyiso", "cts",),
    "cts-test": ("nyiso", "cts", "--bid", "5", "--external-price", "30", "--start", D0.isoformat(), "--days", "2"),
    "cts-export": ("nyiso", "cts", "--direction", "export", "--bid", "0", "--external-price", "45", "--start",
                   D0.isoformat(), "--area", "ISONE"),
}


@pytest.mark.parametrize("label", sorted(CALLS))
def test_output_contract(declared, env, label):
    call = CALLS[label]
    name = ".".join(call[:2])
    doc = check(cli(env, *call), declared["ops"][name]["schema"])
    assert doc["command"] == name and doc["market"] == "nyiso"
    assert doc["provenance"]["market"]["id"] == "nyiso" and doc["provenance"]["run"]
    # the terms of the files you downloaded (`NyisoData.terms`); the status reads the cited tables only, so none
    assert doc["provenance"]["terms"] == ([] if label == "cts-status" else [nyiso_files.TERMS_CODE]), doc["provenance"]
    assert set(doc["conventions"]) >= set(facts.FACTS)
    basis = "inferred" if label == "cts-status" else "synthetic"  # the status reads the cited tables only
    assert doc["provenance"]["inferred"] == doc["inferred"] and doc["provenance"]["basis"] == basis, doc["provenance"]


def test_a_job_detaches_and_is_followed(declared, env):
    op = declared["ops"]["nyiso.proxy"]
    h = check(cli(env, *CALLS["proxy-da"], "--detach"), op["schema"])
    jid = h["job"]["id"] if isinstance(h["job"], dict) else h["job"]
    check(cli(env, "jobs", "status", jid), op["schema"])
    assert check(cli(env, "jobs", "wait", jid, "--timeout-s", "60"), declared["handle"])["state"] == "done"
    res = check(cli(env, "jobs", "results", jid, "--limit", "2"), op["result_schema"])
    assert res["market"] == "nyiso" and len(res["proxies"]) == 2 and res["total"] == 4, "--limit reshows a stored result"


# ---- what the ops answer ------------------------------------------------------------------------------------------
def test_proxy_decomposition(env, world):
    doc = out_of(cli(env, *CALLS["proxy-rt"]))
    assert doc["days"] == [D0.isoformat()] and doc["total"] == 4 and len(doc["proxies"]) == 2
    full = out_of(cli(env, "nyiso", "proxy", "--process", "rt", "--start", D0.isoformat(), "--limit", "50"))
    for r in full["proxies"]:
        assert r["seconds"] == 86400, "weighted by the day's seconds, irregular RTD-CAM intervals included"
        assert r["congestion"] == pytest.approx(-r["posted_congestion"], abs=1e-3), "tariff = -posted"
        assert r["lbmp"]["mean"] == pytest.approx(r["energy"] + r["loss"] + r["congestion"], abs=0.02)
    pjm = next(r for r in full["proxies"] if r["key"] == "PJM_GEN_KEYSTONE")
    assert pjm["cts_counterparty"] is True and pjm["kind"] == "ac_interface"
    assert next(r for r in full["proxies"] if r["key"] == "OH_GEN_PROXY")["cts_counterparty"] is False
    assert {r["key"] for r in full["proxies"]} == {"PJM_GEN_KEYSTONE", "NE_GEN_SANDY_PD", "OH_GEN_PROXY", "HQ_GEN_WHEEL"}


def test_external_zones_match_their_proxy_buses(env):
    doc = out_of(cli(env, *CALLS["proxy-da"]))
    zones = {z["zone"]: z for z in doc["external_zones"]}
    assert set(zones) == {"PJM", "NPX", "O H", "H Q"}
    assert all(z["ok"] and z["intervals"] == 48 for z in zones.values())
    assert doc["interfaces"] and doc["interfaces"][0]["interface"].startswith("SCH - ")
    assert any("positive is taken as into New York" in x for x in doc["inferred"]), doc["inferred"]


def test_noncompetitive_is_refused_without_rtc_state(env):
    """MST 17.1.6.3 (FID5470, eff 2026-09-16, pp. 30-33): a non-competitive proxy bus prices at the RTD LBMP
    unless RTC's schedule is constrained at it, and then by the sign of RTC's own proxy LBMP; that RTC state is not
    published. The op used to floor every import and cap every export at $0 (on this world's positive prices every
    export came out at $0.00), so it now refuses with the reason instead."""
    err = check_error(cli(env, "nyiso", "proxy", "--area", "PJM", "--process", "rt", "--noncompetitive",
                          "PJM_GEN_KEYSTONE"), "unavailable")
    assert "RTC" in err["message"] and "17.1.6" in err["message"]


def test_cts_status_needs_no_archive(env, tmp_path):
    e = {**env, "CHATLMP_NYISO_ARCHIVE": str(tmp_path / "absent")}
    doc = check(cli(e, "nyiso", "cts"))
    by = {c["area"]: c for c in doc["counterparties"]}
    assert set(by) == {"PJM", "ISONE"}
    assert by["PJM"]["since"] == "2014-11-04" and by["ISONE"]["since"] == "2015-12-15"
    assert by["PJM"]["cts_bus"]["key"] == "PJM_GEN_KEYSTONE" and by["ISONE"]["cts_bus"]["key"] == "NE_GEN_SANDY_PD"
    assert doc["days"] == [] and doc["test"] is None
    assert doc["rule"]["schedule_rule"]["value"].startswith("scheduled when forecast sink price")
    assert doc["rule"]["bid_max_usd_mwh"]["value"] == 1000 and doc["rule"]["bid_lead_min"]["value"] == 75


def _proxy_rows(world, day, name):
    table = nyiso_data.parse("rt-lbmp-gen", next((world.root / "rt-lbmp-gen" / day.isoformat()).iterdir()))
    return [r for r in table.records if r.name == name]


def test_cts_scheduled_share_matches_the_files(env, world):
    doc = check(cli(env, "nyiso", "cts", "--area", "PJM", "--bid", "5", "--external-price", "30", "--start",
                    D0.isoformat(), "--days", "2"))
    rows = [r for day in (D0, D1) for r in _proxy_rows(world, day, "PJM_GEN_KEYSTONE")]
    passed = [r.seconds for r in rows if r.lbmp - 30 >= 5]
    t = doc["counterparties"][0]["test"]
    assert t["intervals"] == len(rows) and t["seconds"] == sum(r.seconds for r in rows)
    assert t["scheduled_seconds"] == sum(passed) and t["scheduled_intervals"] == len(passed)
    assert doc["days"] == [D0.isoformat(), D1.isoformat()] and doc["test"]["direction"] == "import"
    export = check(cli(env, "nyiso", "cts", "--area", "PJM", "--bid", "5", "--external-price", "30", "--direction",
                       "export", "--start", D0.isoformat(), "--days", "2"))
    assert export["counterparties"][0]["test"]["scheduled_seconds"] == sum(r.seconds for r in rows if 30 - r.lbmp >= 5)


# ---- refusals -----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("call,code,needle", [
    (("nyiso", "proxy", "--start", "2031-01-01"), "not_found", "no `dam-lbmp-gen` file"),
    (("nyiso", "proxy", "--noncompetitive", "PJM_GEN_KEYSTONE"), "invalid_input", "real-time"),
    (("nyiso", "proxy", "--process", "rt", "--noncompetitive", "NOPE"), "invalid_input", "not proxy bus keys"),
    (("nyiso", "proxy", "--process", "rt", "--area", "ISONE", "--noncompetitive", "PJM_GEN_KEYSTONE"), "invalid_input",
     "outside --area"),
    (("nyiso", "proxy", "--proxy", "ZZZ"), "not_found", "no proxy bus matches"),
    (("nyiso", "cts", "--bid", "5"), "invalid_input", "go together"),
    (("nyiso", "cts", "--external-price", "5"), "invalid_input", "go together"),
    (("nyiso", "cts", "--bid", "5000", "--external-price", "5"), "invalid_input", "CTS bid limits"),
])
def test_bad_requests_are_refused_with_the_reason(env, call, code, needle):
    assert needle in check_error(cli(env, *call), code)["message"]


@pytest.mark.parametrize("call,what", [
    (("nyiso", "proxy"), "dam-lbmp-gen"), (("nyiso", "proxy", "--process", "rt"), "rt-lbmp-gen"),
    (("nyiso", "cts", "--bid", "5", "--external-price", "30"), "rt-lbmp-gen"),
])
def test_no_archive_is_a_refusal_with_its_reason(env, tmp_path, call, what):
    e = {**env, "CHATLMP_NYISO_ARCHIVE": str(tmp_path / "absent")}
    err = check_error(cli(e, *call), "unavailable")
    assert what in err["message"] and "fetches nothing" in err["message"], err
    assert "CHATLMP_NYISO_ARCHIVE" in err["fix"] and "chatlmp nyiso import --files" in err["fix"], err


def test_a_file_it_cannot_read_is_a_day_without_data(world, tmp_path, env):
    """A torn or malformed recorded file reports that day, with the reason; it is never a traceback or exit 1."""
    root = tmp_path / "torn"
    (root / "dam-lbmp-gen" / D0.isoformat()).mkdir(parents=True)
    (root / "dam-lbmp-gen" / D0.isoformat() / f"{D0:%Y%m%d}damlbmp_gen.csv").write_text("not,a,file\n1,2\n")
    e = {**env, "CHATLMP_NYISO_ARCHIVE": str(root)}
    doc = check(cli(e, "nyiso", "proxy", "--start", D0.isoformat()))
    assert doc["days"] == [] and doc["proxies"] == [] and "cannot read" in doc["days_without_data"][0]["reason"]


@pytest.mark.parametrize("broken", ["dam-lbmp-zone", "interface-flows"])
def test_a_day_counts_whole_or_not_at_all(world, tmp_path, env, broken):
    root = tmp_path / "torn"
    shutil.copytree(world.root, root)
    f = next((root / broken / D0.isoformat()).iterdir())
    f.write_text("not,a,file\n1,2\n")
    doc = check(cli({**env, "CHATLMP_NYISO_ARCHIVE": str(root)}, "nyiso", "proxy", "--start", D0.isoformat(), "--days", "2"))
    assert doc["days"] == [D1.isoformat()] and doc["days_without_data"][0]["day"] == D0.isoformat()
    assert all(r["seconds"] == 86400 for r in doc["proxies"]), "the unread day adds nothing"


def test_calendar_days_with_no_file_are_named_never_skipped(env):
    doc = check(cli(env, "nyiso", "proxy", "--start", D1.isoformat(), "--days", "3"))
    assert doc["days"] == [D1.isoformat()]
    assert [x["day"] for x in doc["days_without_data"]] == ["2026-07-16", "2026-07-17"]
    assert "no dam-lbmp-gen file" in doc["days_without_data"][0]["reason"]
    err = check_error(cli(env, "nyiso", "proxy", "--start", "2026-07-13"), "not_found")
    assert "2026-07-13" in err["message"]


def test_an_empty_day_folder_is_not_a_recorded_day(world, tmp_path, env):
    root = tmp_path / "gaps"
    shutil.copytree(world.root, root)
    for name in ("2026-11-02", "2026-11-03"):
        (root / "dam-lbmp-gen" / name).mkdir()
    (root / "dam-lbmp-gen" / "2026-11-03" / ".20261103damlbmp_gen.csv.part").write_text("half")
    doc = check(cli({**env, "CHATLMP_NYISO_ARCHIVE": str(root)}, "nyiso", "proxy"))
    assert doc["days"] == [A.FALL.isoformat()] and doc["proxies"]


def test_a_monthly_zip_alone_gives_its_days(world, tmp_path, env):
    root = tmp_path / "monthly"
    src = next((world.root / "dam-lbmp-gen" / D0.isoformat()).iterdir())
    month = root / "dam-lbmp-gen.month" / D0.replace(day=1).isoformat()
    month.mkdir(parents=True)
    with zipfile.ZipFile(month / f"{D0:%Y%m}01damlbmp_gen_csv.zip", "w") as z:
        z.writestr(src.name, src.read_bytes())
    doc = check(cli({**env, "CHATLMP_NYISO_ARCHIVE": str(root)}, "nyiso", "proxy"))
    assert doc["days"] == [D0.isoformat()] and doc["proxies"][0]["intervals"] == 24




# ---- cancellation, vintages ---------------------------------------------------------------------------------------
def test_cancellation_returns_the_days_finished(world, monkeypatch):
    """Between days, a cancel stops the op and marks the result partial: it is never stored as the whole answer."""
    from chatlmp.agent.ops import Ctx

    from chatlmp_nyiso.commands import nyiso as N

    monkeypatch.setenv("CHATLMP_NYISO_ARCHIVE", str(world.root))
    monkeypatch.setattr(N, "_data", lambda: (_FakeMarket(), prov.NyisoData(world.root)))
    seen = [False, True]
    out = N.run_proxy(N.ProxyIn(start=D0, days=2, process="da"), Ctx(cancelled=lambda: seen.pop(0) if seen else True))
    assert out["partial"] is True and out["days"] == [D0.isoformat()] and out["proxies"]
    out2 = N.run_cts(N.CtsIn(start=D0, days=2, bid=1.0, external_price=30.0), Ctx(cancelled=lambda: True))
    assert out2["partial"] is True and out2["days"] == []


class _FakeMarket:
    id = "nyiso"
    title = "NYISO"


def _extra(world, name, inp, monkeypatch):
    from chatlmp_nyiso.commands import nyiso as N

    monkeypatch.setattr(N, "_data", lambda: (_FakeMarket(), prov.NyisoData(world.root)))
    monkeypatch.setattr(N.K, "market_stamp", lambda m: {"market": m.id})
    return getattr(N, name)(inp)


def test_hash_extra_names_every_archive_vintage_read(world, tmp_path, monkeypatch):
    import shutil

    from chatlmp_nyiso.commands import nyiso as N

    copy = tmp_path / "copy"
    shutil.copytree(world.root, copy)
    world2 = type("W", (), {"root": copy})
    inp = N.ProxyIn(start=D0, days=2, process="rt")
    a = _extra(world2, "_proxy_extra", inp, monkeypatch)
    assert set(a["files"]) == {"rt-lbmp-gen", "rt-lbmp-zone", "interface-flows"} and a["params"]
    assert a["files"]["rt-lbmp-gen"][D0.isoformat()], "the file behind the day is named"
    f = next((copy / "rt-lbmp-gen" / D0.isoformat()).iterdir())
    f.write_text(f.read_text() + "\n", newline="")
    b = _extra(world2, "_proxy_extra", inp, monkeypatch)
    assert a["files"]["rt-lbmp-gen"] != b["files"]["rt-lbmp-gen"]
    assert a["files"]["rt-lbmp-zone"] == b["files"]["rt-lbmp-zone"]
    c = _extra(world2, "_cts_extra", N.CtsIn(start=D0, days=2, bid=1.0, external_price=30.0), monkeypatch)
    assert set(c["files"]) == {"rt-lbmp-gen"} and c["files"]["rt-lbmp-gen"][D0.isoformat()]


def test_the_same_request_reuses_its_stored_result_until_a_file_changes(env, world, tmp_path):
    first = check(cli(env, *CALLS["cts-test"]))
    again = check(cli(env, *CALLS["cts-test"]))
    assert again["provenance"]["run"] == first["provenance"]["run"] and again["counterparties"] == first["counterparties"]
    # a changed file is a new run: the old result is never served for the new bytes
    day = world.root / "rt-lbmp-gen" / D0.isoformat()
    f = next(day.iterdir())
    original = f.read_bytes()
    try:
        f.write_bytes(original + b"\n")
        moved = check(cli(env, *CALLS["cts-test"]))
        assert moved["provenance"]["run"] != first["provenance"]["run"]
    finally:
        f.write_bytes(original)


def test_the_run_hash_does_not_depend_on_the_hash_seed(env):
    """`market_stamp` is the base's canonical digest and `market.MARKET` a plain `Market`: two processes must agree, or
    no request ever shares a job."""
    from chatlmp_markets import Market

    from chatlmp_nyiso.market import MARKET

    assert type(MARKET) is Market, "no workaround of this package stands in for the base's digest"
    runs = {seed: check(cli({**env, "PYTHONHASHSEED": seed}, "markets", "params", "--market", "nyiso", "--at",
                            D0.isoformat(), "--prefix", "reserves."))["provenance"]["run"] for seed in ("1", "2", "3")}
    assert len(set(runs.values())) == 1, runs


# ---- the generic markets.* ops on this market -----------------------------------------------------------------------
GENERIC = {
    "markets.list": ("markets", "list", "--market", "nyiso"),
    "markets.decompose": ("markets", "decompose", "--market", "nyiso", "--day", D0.isoformat(), "--limit", "5"),
    "markets.constraints": ("markets", "constraints", "--market", "nyiso", "--day", D0.isoformat()),
    "markets.losses": ("markets", "losses", "--market", "nyiso", "--day", D0.isoformat(), "--limit", "5"),
    "markets.sf": ("markets", "sf", "--market", "nyiso", "--day", D0.isoformat(), "--limit", "2"),
    "markets.params": ("markets", "params", "--market", "nyiso", "--at", D0.isoformat(), "--prefix", "losses."),
    "markets.backcast": ("markets", "backcast", "--market", "nyiso", "--rung", "E0", "--days", "2"),
}


@pytest.mark.parametrize("label", sorted(GENERIC))
def test_generic_ops_answer_for_nyiso(env, label):
    call = GENERIC[label]
    rec = cli(env, *call)
    doc = check(rec)
    if label != "markets.list":
        assert doc["provenance"]["market"]["id"] == "nyiso", doc["provenance"]
    if label.startswith("markets.decompose"):
        assert doc["ok"], doc.get("reasons")


def test_a_generic_result_names_the_terms_of_your_nyiso_files(env):
    """`NyisoData.terms`: a `markets.*` result read from the files you downloaded names their terms code in
    `provenance.terms`, and the listing names it as the market's; the parameter tables cite NYISO's public tariff and
    manuals, so a `markets.params` result names none."""
    from chatlmp_nyiso.files import TERMS_CODE

    assert document(cli(env, *GENERIC["markets.decompose"]))["provenance"]["terms"] == [TERMS_CODE]
    assert document(cli(env, *GENERIC["markets.params"]))["provenance"]["terms"] == []
    assert document(cli(env, *GENERIC["markets.list"]))["markets"][0]["terms"] == [TERMS_CODE]


def test_a_bare_call_reads_the_default_source_and_every_source_can_be_named(env):
    day = D0.isoformat()
    listed = document(cli(env, *GENERIC["markets.list"]))["markets"][0]
    assert listed["default_source"] == "damlbmp_gen"
    assert set(listed["price_sources"]) == {"damlbmp_gen", "damlbmp_zone", "realtime_gen", "realtime_zone"}
    assert document(cli(env, *GENERIC["markets.decompose"]))["source"] == "damlbmp_gen"
    for source in ("damlbmp_zone", "realtime_gen", "realtime_zone"):
        doc = check(cli(env, "markets", "decompose", "--market", "nyiso", "--day", day, "--source", source, "--limit", "3"))
        assert doc["ok"] and doc["source"] == source, doc.get("reasons")
    rt = document(cli(env, "markets", "constraints", "--market", "nyiso", "--day", day, "--source", "realtime_gen"))
    assert rt["constraints"] != document(cli(env, *GENERIC["markets.constraints"]))["constraints"], "real time's own rows"
    err = check_error(cli(env, "markets", "decompose", "--market", "nyiso", "--day", day, "--source", "nonsense"), "invalid_input")
    assert "damlbmp_gen" in err["fix"] and "realtime_zone" in err["fix"]


def test_backcast_scores_a_named_source_against_its_own_bars(env):
    doc = document(cli(env, "markets", "backcast", "--market", "nyiso", "--rung", "E0", "--source", "realtime_gen",
                       "--days", "2"))
    assert doc["source"] == "realtime_gen" and doc["ok"], doc.get("reasons")
    identity = next(b for b in doc["bars"] if b["metric"] == "identity")
    assert identity["le"] == 0.02, "real time's tolerance, not the day-ahead one"


def test_the_market_speaks_in_generic_results_help_and_guide(env):
    decompose = document(cli(env, *GENERIC["markets.decompose"]))
    assert decompose["market_notes"] == list(facts.op_notes("markets.decompose"))
    assert decompose["market_notes"][0] == facts.FACTS["signs"]
    text = cli(env, "markets", "decompose", "--help")["stdout"]
    squeezed = " ".join(text.split())
    assert "For nyiso:" in squeezed and "-γC" in squeezed and "chatlmp nyiso proxy --start <day>" in squeezed
    backcast = cli(env, "markets", "backcast", "--help")["stdout"]
    assert "chatlmp_nyiso.backcast.run E0" in " ".join(backcast.split())
    guide = document(cli(env, "markets", "guide", "--market", "nyiso"))["market"]
    assert guide["notes"]["markets.backcast"] == list(facts.op_notes("markets.backcast"))
    assert guide["notes"]["markets.nodes"] == list(facts.op_notes("markets.nodes"))
    assert "neither matched nor verified" in guide["notes"]["markets.nodes"][0]


def test_a_read_finding_reaches_the_result(env, world, tmp_path):
    import shutil

    root = tmp_path / "copy"
    shutil.copytree(world.root, root)
    f = next((root / "dam-lbmp-gen" / D0.isoformat()).iterdir())
    lines = f.read_text().splitlines()
    last = lines[-1].split(",")[0]
    f.write_text("\n".join(x for x in lines if x.split(",")[0] != last) + "\n")
    e = {**env, "CHATLMP_NYISO_ARCHIVE": str(root)}
    doc = document(cli(e, "markets", "decompose", "--market", "nyiso", "--day", D0.isoformat(), "--limit", "2"))
    assert any(x.startswith("dam-lbmp-gen: missing:") for x in doc["issues"]), doc["issues"]


def test_a_refusal_gives_the_markets_own_reason(env, tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    e = {**env, "CHATLMP_NYISO_ARCHIVE": str(root)}
    err = check_error(cli(e, "markets", "constraints", "--market", "nyiso"), "unavailable")
    assert "fetches nothing" in err["message"] and err["details"]["reason"], err
    assert "--install" in check_error(cli(env, "markets", "nodes", "--market", "nyiso"), "unavailable")["message"]


def test_the_generic_ops_keep_the_contract_with_nyisos_additions(env):
    """The market data ops, with this package's notes and next steps added. The shared layer's release and verification
    commands (`markets.build`, `.fetch`, `.verify`) take none of NYISO's additions; their contract is the shared
    layer's own suite's."""
    bad = probe(env, """
import json
from chatlmp_markets import testing as kit
release = {"markets.build", "markets.fetch", "markets.verify"}
print(json.dumps([f"{op.name}: {x}" for op in kit.ops_under("markets.") if op.name not in release for x in kit.check_op(op)]))
""")
    assert bad == []


def test_every_read_of_a_generic_op_is_stamped(env):
    """The shared kit runs each op's `hash_extra` and then the op on a recording `MarketData`: a read with no stamp would
    let a changed file answer from a stored result. E2's reads go through the harness's `inputs_key`, which the kit does
    not look at; `test_backcast.test_e2_stamp_follows_each_file_it_reads` holds those."""
    day = D0.isoformat()
    bad = probe(env, f"""
import json
from chatlmp.agent.ops import registry
from chatlmp_markets import testing as kit
ops = registry()
calls = [("markets.decompose", dict(day="{day}")), ("markets.constraints", dict(day="{day}")), ("markets.losses", dict(day="{day}")),
         ("markets.sf", dict(day="{day}")), ("markets.params", dict(at="{day}")),
         ("markets.backcast", dict(rung="E0", start="{day}", days=1)), ("markets.backcast", dict(rung="E1", start="{day}", days=1)),
         ("markets.guide", dict())]
print(json.dumps([x for name, inp in calls for x in kit.uncovered_reads(ops[name], dict(market="nyiso", **inp), "nyiso")]))
""")
    assert bad == []


def test_a_generic_backcast_says_what_nyisos_e2_inferred(env):
    doc = check(cli(env, "markets", "backcast", "--market", "nyiso", "--rung", "E2", "--start", D0.isoformat(), "--days", "1"))
    said = " ".join(doc["provenance"]["inferred"])
    assert doc["provenance"]["basis"] == "synthetic" and "does not say" not in said, said  # the mark beats `inferred`
    for needle in ("day-ahead commitment", "masked offers", "net interchange", "spinning-reserve requirement", "demand"):
        assert needle in said, needle


# ---- the engine's agent surface, on this package's own ops ---------------------------------------------------------
@pytest.mark.parametrize("label", sorted(CALLS))
def test_a_result_leads_with_what_must_be_read(env, label):
    """As the engine's field-order test does, measured on the bytes printed."""
    from chatlmp_markets.commands.common import READ_FIRST

    rec = cli(env, *CALLS[label])
    doc = check(rec)
    lead = [k for k in READ_FIRST if k in doc]
    assert "notes" in lead and list(doc)[: 2 + len(lead)] == ["command", "schema_version", *lead], list(doc)
    bulky = [k for k, v in doc.items() if k not in ("market_notes", "provenance") and isinstance(v, (list, dict)) and v
             and (isinstance(v, dict) or isinstance(v[0], dict))]
    first = min(rec["stdout"].index(f'"{k}": ') for k in bulky)
    assert all(rec["stdout"].index(f'"{k}": ') < first for k in lead), (lead, bulky)


def test_a_stored_result_keeps_the_order(env):
    check(cli(env, *CALLS["proxy-da"]))
    again = check(cli(env, *CALLS["proxy-da"]))
    keys = list(again)
    assert again["provenance"]["cached"] is True and keys[2] == "synthetic" and keys.index("notes") < keys.index("proxies")


@pytest.mark.parametrize("call", [CALLS["proxy-da"], CALLS["cts-test"],
                                  ("markets", "decompose", "--market", "nyiso", "--day", D0.isoformat(), "--limit", "2"),
                                  ("markets", "constraints", "--market", "nyiso", "--day", D0.isoformat())],
                         ids=["proxy", "cts-test", "decompose", "constraints"])
def test_every_read_of_the_invented_world_says_so_first(env, call):
    doc = check(cli(env, *call))
    prov = doc["provenance"]
    assert prov["synthetic"] is True and prov["basis"] == "synthetic" and "invented" in prov["synthetic_reason"], prov
    assert list(doc)[2] == "synthetic" and doc["synthetic"].startswith("SYNTHETIC:"), list(doc)


def test_the_cited_tables_beside_an_invented_archive_are_not_marked(env):
    doc = check(cli(env, *CALLS["cts-status"]))
    assert doc["provenance"]["synthetic"] is False and "synthetic" not in doc


def test_taking_the_mark_away_is_a_new_run_and_the_basis_is_what_was_read(env, tmp_path):
    from chatlmp_markets.data import SYNTHETIC_FILE

    fresh = A.build(tmp_path / "archive")
    e = {**env, "CHATLMP_NYISO_ARCHIVE": str(fresh.root)}
    marked = check(cli(e, *CALLS["proxy-da"]))
    (fresh.root / SYNTHETIC_FILE).unlink()
    unmarked = check(cli(e, *CALLS["proxy-da"]))
    assert unmarked["provenance"]["run"] != marked["provenance"]["run"]
    assert unmarked["provenance"]["synthetic"] is False and unmarked["provenance"]["basis"] == "inferred"
    assert "synthetic" not in unmarked


def test_markets_nodes_refuses_until_the_node_registry_ships(env):
    assert "node registry" in check_error(cli(env, "markets", "nodes", "--market", "nyiso"), "unavailable")["message"]


def test_generic_views_read_what_the_guide_says(env, world):
    """Each generic op's numbers are in canonical sign, as the guide says; nyiso.proxy shows the posted sign too."""
    con = document(cli(env, *GENERIC["markets.constraints"]))
    assert con["shadow_sign"] == -1 and max(c["max_mu"] for c in con["constraints"]) == 31.0, "μ, the positive of the posted cost"
    dec = document(cli(env, "markets", "decompose", "--market", "nyiso", "--day", D0.isoformat(), "--location", "KEYSTONE"))
    row = dec["locations"][0]
    table = nyiso_data.parse("dam-lbmp-gen", next((world.root / "dam-lbmp-gen" / D0.isoformat()).iterdir()))
    posted = next(r for r in table.records if r.name == "PJM_GEN_KEYSTONE" and r.interval_end.isoformat().startswith(dec["interval"][:19]))
    assert posted.congestion != 0 and row["congestion"] == pytest.approx(-posted.congestion, abs=1e-3), "congestion = γC = -posted"
    assert row["lmp"] == pytest.approx(row["energy"] + row["loss"] + row["congestion"], abs=0.01)
    listed = document(cli(env, *GENERIC["markets.list"]))
    assert listed["markets"][0]["docs"] == ["docs/guide/nyiso.md"]
    assert listed["markets"][0]["has"]["prices"] and listed["markets"][0]["has"]["constraints"]


def test_the_proxy_rows_are_in_the_generic_decomposition(env):
    dec = document(cli(env, "markets", "decompose", "--market", "nyiso", "--day", D0.isoformat(), "--location",
                       "KEYSTONE", "--limit", "5"))
    assert [x["location"] for x in dec["locations"]] == ["PJM_GEN_KEYSTONE"]


def test_the_market_names_no_fetch_source(env):
    """This package fetches nothing: the market lists no download source, and its data hosts are a cited record only."""
    from chatlmp_nyiso.market import MARKET

    assert MARKET.sources == ()
    doc = check(cli(env, "markets", "params", "--market", "nyiso", "--prefix", "data_hosts."))
    assert "data_hosts.client.name_policy" not in json.dumps(doc)


def test_an_op_exits_cleanly_with_an_empty_archive_folder(env, tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    e = {**env, "CHATLMP_NYISO_ARCHIVE": str(root)}
    check_error(cli(e, "markets", "constraints", "--market", "nyiso"), "unavailable")
    check_error(cli(e, "markets", "backcast", "--market", "nyiso"), "unavailable")
    check_error(cli(e, "nyiso", "proxy"), "unavailable")
    check_error(cli(e, "nyiso", "cts", "--bid", "5", "--external-price", "30"), "unavailable")
    assert check(cli(e, "nyiso", "cts"))["counterparties"]


def test_no_archive_write_from_any_generic_or_nyiso_op(world, env):
    before = sorted((str(p.relative_to(world.root)), p.stat().st_mtime_ns, p.stat().st_size) for p in world.root.rglob("*") if p.is_file())
    for call in [*CALLS.values(), *GENERIC.values()]:
        cli(env, *call)
    assert before == sorted((str(p.relative_to(world.root)), p.stat().st_mtime_ns, p.stat().st_size) for p in world.root.rglob("*") if p.is_file())


# ---- the Markets view's route, as NYISO's sections reach it ------------------------------------------------------------
VIEW_ROUTE = """
import json, sys
from chatlmp_markets import api
status, doc = api.run(sys.argv[1], json.loads(sys.argv[2]))
print(json.dumps({"status": status, "doc": doc}, default=str))
"""


def view_route(env: dict, name: str, inputs: dict) -> dict:
    p = subprocess.run([sys.executable, "-c", VIEW_ROUTE, name, json.dumps(inputs)], capture_output=True, text=True, env=env,
                       timeout=300, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-2000:]
    return json.loads(p.stdout.splitlines()[-1])


def test_nyiso_registers_no_route_of_its_own():
    from chatlmp_nyiso.plugin import PLUGIN

    assert not PLUGIN.routers  # its sections use /api/markets/op, so that route's `view_status` is the one that applies


def test_an_expected_refusal_answers_200_on_the_view_route(env, tmp_path):
    empty = tmp_path / "no-archive"
    empty.mkdir()
    got = view_route({**env, "CHATLMP_NYISO_ARCHIVE": str(empty)}, "markets.decompose", {"market": "nyiso", "day": D0.isoformat()})
    assert got["status"] == 200 and got["doc"]["error"]["code"] == "unavailable"
    assert got["doc"]["error"]["details"]["cause"] == "no_data"


@pytest.mark.parametrize("op", ["markets.decompose", "markets.constraints"])
def test_the_results_the_sections_label_carry_their_currency(env, op):
    got = view_route(env, op, {"market": "nyiso", "day": D0.isoformat()})
    assert got["status"] == 200 and got["doc"]["currency"] == "USD"
