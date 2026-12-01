"""Plug-ins (packages/solver/src/chatlmp/plugins.py; docs/extending.md "Plug-ins"): discovery, load order, requirements, refused
duplicates and the owner every listing names.

Plug-ins load once per process, so every check that loads one runs in a subprocess of its own with `CHATLMP_PLUGINS`
naming small test-only plug-ins (tests/fixtures/plugins). The ordering rules are also checked in-process on bare
`Plugin` records, which touches no registry.
"""
from __future__ import annotations

import itertools
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from chatlmp import plugins
from chatlmp.plugins import Plugin, PluginError

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "plugins"
M = "chatlmp_testplugins"


def _env(env: dict, spec: str | None, *paths: Path) -> dict:
    e = dict(env, PYTHONPATH=os.pathsep.join([str(FIXTURES), *map(str, paths), env.get("PYTHONPATH", "")])
             .rstrip(os.pathsep))
    if spec is None:
        e.pop(plugins.ENV, None)
    else:
        e[plugins.ENV] = spec
    return e


def chatlmp(env: dict, spec: str | None, *args: str, path: tuple[Path, ...] = ()) -> tuple[int, dict]:
    """Run the CLI with these plug-ins (and `path` on PYTHONPATH too): (exit code, its JSON)."""
    r = subprocess.run([sys.executable, "-c", "import sys; from chatlmp.agent.cli import main; sys.exit(main())",
                        *args], env=_env(env, spec, *path), capture_output=True, text=True, timeout=300)
    try:
        return r.returncode, json.loads(r.stdout)
    except ValueError:
        raise AssertionError(f"not JSON (exit {r.returncode}): {r.stdout[-2000:]}\n{r.stderr[-2000:]}") from None


def python(env: dict, spec: str | None, code: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", code], env=_env(env, spec), capture_output=True, text=True,
                          timeout=300)


def specs(*names: str) -> str:
    return ",".join(f"{M}:{n}" for n in names)


# ---- ordering, in-process -----------------------------------------------------------------------------
def test_load_order_is_requirements_first_then_names_whatever_the_order_given():
    a, b, s, z = Plugin("alpha"), Plugin("beta"), Plugin("alpha-beta", requires=("alpha", "beta")), Plugin("zeta")
    for perm in itertools.permutations([s, z, b, a]):
        assert [p.name for p in plugins.order(list(perm))] == ["alpha", "beta", "alpha-beta", "zeta"]


def test_order_refuses_a_missing_requirement_a_cycle_and_two_plugins_of_one_name():
    with pytest.raises(PluginError, match=r"plug-in 'alpha-beta' .*requires plug-in 'beta', which is not loaded"):
        plugins.order([Plugin("alpha"), Plugin("alpha-beta", requires=("alpha", "beta"))])
    with pytest.raises(PluginError, match="cycle"):
        plugins.order([Plugin("a", requires=("b",)), Plugin("b", requires=("a",))])
    with pytest.raises(PluginError, match="two plug-ins are named 'alpha'"):
        plugins.order([Plugin("alpha", module="one"), Plugin("alpha", module="two")])


def test_the_variable_lists_modules_and_empty_means_none(monkeypatch):
    monkeypatch.setenv(plugins.ENV, " a.plugin , b.plugin:OTHER ,,")
    assert [s for s, _, _ in plugins.specs()] == ["a.plugin", "b.plugin:OTHER"]
    monkeypatch.setenv(plugins.ENV, "")
    assert plugins.specs() == []
    monkeypatch.delenv(plugins.ENV)
    from importlib.metadata import entry_points

    assert sorted(s for s, _, _ in plugins.specs()) == sorted(ep.value for ep in entry_points(group=plugins.GROUP))


def test_claims_refuse_a_second_owner_and_name_both():
    c = plugins.Claims("case")
    c.claim("x", "alpha")
    c.claim("x", "alpha")  # the same owner again replaces, as a re-registered upload does
    with pytest.raises(PluginError, match="case 'x' is registered by both plug-in 'alpha' and plug-in 'beta'"):
        c.claim("x", "beta")
    with pytest.raises(PluginError, match="by both plug-in 'alpha' and the core"):
        c.claim("x", plugins.CORE)


# ---- several plug-ins at once, in subprocesses ---------------------------------------------------------------
def test_several_plugins_load_in_order_and_every_listing_names_its_owner(env):
    spec = specs("SEAMS", "BETA", "ALPHA")  # the seams package first: it still loads after both markets
    code, doc = chatlmp(env, spec, "doctor", "--no-ui")
    assert code == 0, doc
    assert [p["name"] for p in doc["plugins"]] == ["alpha", "beta", "alpha-beta"]
    assert {p["name"]: p["source"] for p in doc["plugins"]} == dict.fromkeys(["alpha", "beta", "alpha-beta"],
                                                                              plugins.ENV)
    assert doc["plugins"][2]["requires"] == ["alpha", "beta"]
    cases = {c["id"]: c["plugin"] for c in doc["cases"]}
    assert cases["alpha-case"] == "alpha" and cases["beta-case"] == "beta" and cases["ieee118"] == "core"
    assert {i["id"]: i["plugin"] for i in doc["inputs"]} == {"alpha_input": "alpha", "basemap": "core"}
    assert {k: f["plugin"] for k, f in doc["features"].items()} == {"alpha_feature": "alpha", "basemap": "core"}

    code, out = chatlmp(env, spec, "commands")
    assert code == 0, out
    owner = {c["command"]: c["plugin"] for c in out["commands"]}
    assert (owner["alpha hello"], owner["beta hello"], owner["seams hello"]) == ("alpha", "beta", "alpha-beta")
    # only what was named loads: an installed plug-in's commands would carry its own name
    assert owner["dc"] == "core" and set(owner.values()) == {"core", "alpha", "beta", "alpha-beta"}
    code, out = chatlmp(env, spec, "alpha", "hello")
    assert code == 0 and out["hello"] == "alpha", out
    code, out = chatlmp(env, spec, "cases", "list")
    assert {c["id"]: c["plugin"] for c in out["cases"]}["beta-case"] == "beta"

    r = python(env, spec, "from fastapi.testclient import TestClient; from chatlmp.api.app import app; "
                          "c = TestClient(app, base_url='http://127.0.0.1'); "
                          "print(c.get('/api/alpha/ping').json(), [t['id'] for t in c.get('/api/tools').json()['tools']])")
    assert r.returncode == 0, r.stderr[-3000:]
    assert "{'ok': True}" in r.stdout and "'alpha'" in r.stdout


def test_a_missing_requirement_stops_the_start_and_names_it(env):
    code, out = chatlmp(env, specs("SEAMS", "ALPHA"), "commands")
    assert code == 2, out
    msg = out["error"]["message"]
    assert "'alpha-beta'" in msg and "'beta'" in msg and "not loaded" in msg
    assert plugins.ENV in out["error"]["fix"]
    code, out = chatlmp(env, specs("LONELY"), "doctor", "--no-ui")
    assert code == 2 and "'nowhere-market'" in out["error"]["message"], out
    code, out = chatlmp(env, specs("CYCLE_A", "CYCLE_B"), "commands")
    assert code == 2 and "cycle" in out["error"]["message"], out
    code, out = chatlmp(env, "no_such_plugin_module", "commands")
    assert code == 2 and "'no_such_plugin_module'" in out["error"]["message"], out
    code, out = chatlmp(env, specs("ALPHA", "SAME_NAME"), "commands")
    assert code == 2 and "two plug-ins are named 'alpha'" in out["error"]["message"], out


@pytest.mark.parametrize("dup, args, message", [
    ("DUP_CASE", ("cases", "list"), "case 'alpha-case' is registered by both plug-in 'alpha' and plug-in 'dupcase'"),
    ("CORE_CASE", ("cases", "list"), "case 'ieee118' is registered by both the core and plug-in 'corecase'"),
    ("DUP_COMMAND", ("commands",), "command 'alpha.hello' is registered by both plug-in 'alpha' and plug-in "
                                   "'dupcommand'"),
    ("CORE_COMMAND", ("commands",), "command 'dc' is registered by both the core and plug-in 'corecommand'"),
    ("DUP_CASE", ("commands",), "case 'alpha-case' is registered by both"),  # at start, before any case is read
    ("DUP_NEED", ("commands",), "input 'alpha_input' is registered by both plug-in 'alpha' and plug-in 'dupneed'"),
    ("CORE_FEATURE", ("doctor", "--no-ui"), "feature 'basemap' is registered by both plug-in 'corefeature' and the "
                                            "core"),
    ("KIND_B", ("commands",), "session kind 'tariff' is registered by both plug-in 'kind-a' and plug-in 'kind-b'"),
])
def test_two_owners_of_one_name_are_refused_naming_both(env, dup, args, message):
    code, out = chatlmp(env, specs("KIND_A" if dup == "KIND_B" else "ALPHA", dup), *args)
    assert code == 2, out
    assert message in out["error"]["message"], out


@pytest.mark.parametrize("dup, message", [
    ("DUP_TOOL", "tool 'alpha' is registered by both plug-in 'alpha' and plug-in 'duptool'"),
    ("DUP_KEY", "tool key '9' is registered by both plug-in 'alpha' and plug-in 'dupkey'"),
    ("DUP_ROUTE", "route 'GET /api/alpha/ping' is registered by both plug-in 'alpha' and plug-in 'duproute'"),
])
def test_the_api_refuses_to_start_on_a_duplicate_tool_or_route(env, dup, message):
    r = python(env, specs("ALPHA", dup), "import chatlmp.api.app")
    assert r.returncode != 0
    assert "PluginError" in r.stderr and message in r.stderr, r.stderr[-3000:]


# A plug-in route that an earlier route of another owner matches (Starlette answers a request from the first route that
# matches it) was never reached, and the start raised nothing: only literal method-and-path strings were compared.
@pytest.mark.parametrize("plugin, message", [
    ("SHADOWED_ROUTE", "route 'GET /api/uploads/special' of plug-in 'shadowed' is never reached: 'GET /api/uploads/{uid}' "
                       "of the core answers it first"),
    ("SHADOWED_RUN", "route 'GET /api/runs/special' of plug-in 'shadowedrun' is never reached: 'GET /api/runs/{run_id}' "
                     "of the core answers it first"),
])
def test_the_api_refuses_to_start_on_a_route_another_owner_answers_first(env, plugin, message):
    r = python(env, specs(plugin), "import chatlmp.api.app")
    assert r.returncode != 0
    assert "PluginError" in r.stderr and message in r.stderr, r.stderr[-3000:]


def test_a_plugin_route_no_other_route_matches_starts_and_answers(env):
    code = ("from fastapi.testclient import TestClient; import chatlmp.api.app as a; "
            "c = TestClient(a.app, base_url='http://127.0.0.1'); r = c.get('/api/uploads/special/extra/deep'); "
            "print(r.status_code, r.json())")
    r = python(env, specs("OPEN_ROUTE"), code)
    assert r.returncode == 0, r.stderr[-3000:]
    assert r.stdout.strip().splitlines()[-1] == "200 {'ok': True}"


# A registration at a plug-in module's top level, made while discovery imports it, was filed under the core (no
# plug-in is loaded yet then), and a tool's whatever registered it, so it escaped the duplicate-owner check: a plug-in
# replaced the core's ieee118 (with the core's own provider class) and two plug-ins one case id, command or tool, the
# last silently answering. Its own registrations are now the plug-in's, and a second owner is refused naming both.
@pytest.mark.parametrize("spec, args, message", [
    ("tp_imp_core", ("cases", "list"), "case 'ieee118' is registered by both the core and"),
    ("tp_imp_a,tp_imp_b", ("cases", "list"), "case 'imp-dup' is registered by both plug-in 'impa' and"),
    ("tp_imp_a,tp_imp_c", ("commands",), "command 'imp.hello' is registered by both plug-in 'impa' and"),
])
def test_a_registration_made_while_a_plugin_is_imported_cannot_take_an_owned_name(env, spec, args, message):
    code, out = chatlmp(env, spec, *args)
    assert code == 2, (spec, out)
    assert message in out["error"]["message"] and spec.split(",")[-1] in out["error"]["message"], out


def test_a_tool_registered_while_a_plugin_is_imported_cannot_take_an_owned_id(env):
    r = python(env, "tp_imp_a,tp_imp_d", "import chatlmp.api.app")
    assert r.returncode != 0 and "tool 'imp-tool' is registered by both plug-in 'impa' and" in r.stderr, \
        r.stderr[-3000:]


def test_what_a_plugin_registers_while_it_is_imported_is_listed_as_its_own(env):
    code, doc = chatlmp(env, "tp_imp_a", "doctor", "--no-ui")
    assert code in (0, 4), doc
    doc = doc.get("error", {}).get("details", doc)
    assert {c["id"]: c["plugin"] for c in doc["cases"]}["imp-dup"] == "impa"
    code, out = chatlmp(env, "tp_imp_a", "commands")
    assert code == 0, out
    assert {c["command"]: c["plugin"] for c in out["commands"]}["imp hello"] == "impa"
    r = python(env, "tp_imp_a", "from chatlmp import tools; print({t.id: tools.owner(t.id) for t in tools.tools()})")
    assert r.returncode == 0 and "'imp-tool': 'impa'" in r.stdout and "'solve': 'core'" in r.stdout, r.stderr[-3000:]


def test_without_plugins_only_the_core_is_there_and_exit_codes_hold(env):
    code, out = chatlmp(env, "", "commands")
    assert code == 0
    assert {c["plugin"] for c in out["commands"]} == {"core"}
    assert "alpha hello" not in {c["command"] for c in out["commands"]}
    code, doc = chatlmp(env, "", "doctor", "--no-ui")
    assert code in (0, 4), doc  # 4: no case built (a run without data), as without plug-ins before
    assert doc.get("plugins", (doc.get("error") or {}).get("details", {}).get("plugins")) == []
    inputs = doc.get("inputs") or doc["error"]["details"]["inputs"]
    assert [i["id"] for i in inputs] == ["basemap"]
    code, out = chatlmp(env, "", "alpha", "hello")
    assert code == 2 and out["error"]["code"] == "usage", out  # a plug-in's command: no such command here
    code, out = chatlmp(env, "", "cases", "show", "alpha-case")
    assert code == 3, out  # a plug-in's case: not found, as any unknown case


def test_an_installed_plugin_loads_unless_the_variable_names_others(env, tmp_path):
    """An installed package's entry point (`chatlmp.plugins`) loads with the variable unset; set, only the modules it
    names load (empty: none). The installed package here is a bare distribution record on PYTHONPATH whose entry point
    is the alpha test plug-in."""
    dist = tmp_path / "chatlmp_alpha_test-0.1.dist-info"
    dist.mkdir()
    (dist / "METADATA").write_text("Metadata-Version: 2.1\nName: chatlmp-alpha-test\nVersion: 0.1\n")
    (dist / "entry_points.txt").write_text(f"[{plugins.GROUP}]\nalpha = {M}:ALPHA\n")

    code, doc = chatlmp(env, None, "doctor", "--no-ui", path=(tmp_path,))
    assert code in (0, 4), doc
    doc = doc.get("error", {}).get("details", doc)
    alpha = [p for p in doc["plugins"] if p["name"] == "alpha"]
    assert len(alpha) == 1 and alpha[0]["source"] == "entry point 'alpha'" and alpha[0]["version"] == "0.1", alpha
    code, out = chatlmp(env, None, "commands", path=(tmp_path,))
    assert code == 0 and {c["command"]: c["plugin"] for c in out["commands"]}["alpha hello"] == "alpha", out

    code, out = chatlmp(env, specs("BETA"), "commands", path=(tmp_path,))
    assert code == 0, out
    assert {c["plugin"] for c in out["commands"]} == {"core", "beta"}  # the installed one stays out
    code, out = chatlmp(env, "", "commands", path=(tmp_path,))
    assert code == 0 and {c["plugin"] for c in out["commands"]} == {"core"}, out


def test_the_engine_fingerprint_hashes_each_plugins_sources(env):
    def engine(spec):
        code, out = chatlmp(env, spec, "version")
        assert code == 0, out
        return out["engine"]

    assert engine(specs("ALPHA")) != engine("")  # its module (a lone file) is the alpha plug-in's root


_MCP = """
import io, json
from chatlmp.agent.errors import AgentError
from chatlmp.agent.mcp import Server
from chatlmp.agent.ops import get, registry
s = Server(io.BytesIO(), all_tools=True)
def call(name, args):
    try:
        return s.call(get(name), args)
    except AgentError as e:
        return {"error": e.code, "message": e.message}
print(json.dumps({"commands": call("commands", {}), "n": len(registry()),
                  "whole": call("schema", {"command": "notes c00"})["summary"],
                  "tools": {t["name"]: t["description"] for t in s.tool_list()},
                  "pick": call("notes.pick", {"interval": 7, "id": 9000})}))
"""


def test_a_plugins_long_summaries_leave_every_command_in_the_mcp_listing(env):
    """A plug-in whose summaries carry pages of notes (a market package's) once cut the default MCP `commands` answer
    to the first 64 of 114 commands, the core's own `opf`, `scopf` and `sweep` among those lost: each listed summary is
    one bounded line, and `schema` keeps the whole."""
    r = python(env, specs("NOTES"), _MCP)
    assert r.returncode == 0, r.stderr[-3000:]
    doc = json.loads(r.stdout.splitlines()[-1])
    out = doc["commands"]
    assert "truncated" not in out, out.get("truncated")
    assert len(out["commands"]) == doc["n"] + 1  # every command, and `mcp`
    assert {"opf", "scopf", "sweep run", "tune run", "timeseries"} <= {c["command"] for c in out["commands"]}
    assert max(len(c["summary"]) for c in out["commands"]) <= 320  # ops.BRIEF_CHARS
    notes = {c["command"]: c["summary"] for c in out["commands"]}["notes c00"]
    assert notes.endswith("…") and "schema" in out["summaries"]
    assert len(doc["whole"]) > 5000  # the whole summary, one call away
    assert len(doc["tools"]["notes_c00"]) < 600 and "`schema`" in doc["tools"]["notes_c00"]


# ---- the case notice (cases/__init__.py) -----------------------------------------------------------------------------
NOTICE = "Test notice: a made-up three-bus grid, not a real one."  # what the NOTICED provider declares
META_NOTICE = "Test notice set by load(): a made-up three-bus grid."  # what only its load() sets

_SURFACES = """
import io, json
from fastapi.testclient import TestClient
from chatlmp.agent.mcp import Server
from chatlmp.agent.ops import get
from chatlmp.api.app import app
from chatlmp.session import Session
api, mcp = TestClient(app, base_url="http://127.0.0.1"), Server(io.BytesIO(), all_tools=True)
ids = ("noticed", "noticed-meta", "noticed-none")
listed = {c["id"]: c["notice"] for c in api.get("/api/cases").json()["cases"] if c["id"] in ids}
opened = {}
for i in ids:
    r = api.post("/api/sessions", json={"case": i, "mode": "dc"})
    assert r.status_code == 200, r.text
    opened[i] = r.json()["network"]["case"]["notice"]
print(json.dumps({"listed": listed, "opened": opened,
                  "mcp": {i: mcp.call(get("dc"), {"case": i, "limit": 1}).get("notice") for i in ids},
                  "meta": {i: Session(i).case.meta.get("notice") for i in ids}}))
"""


def test_a_case_notice_reaches_every_surface_that_presents_the_case(env):
    """A case's notice shows wherever the case is presented: the case lists and `doctor` (the one its provider
    declares: they load no case), `cases show`, an MCP result and the API's network payload (either kind). The edited
    case a session holds keeps `meta["notice"]` through its Network. A case without one shows none."""
    spec = specs("NOTICED")
    want = {"noticed": NOTICE, "noticed-meta": META_NOTICE, "noticed-none": None}
    declared = {"noticed": NOTICE, "noticed-meta": None, "noticed-none": None}
    code, doc = chatlmp(env, spec, "doctor", "--no-ui")
    assert code == 0, doc
    assert {c["id"]: c["notice"] for c in doc["cases"] if c["id"] in want} == declared
    code, out = chatlmp(env, spec, "cases", "list")
    assert code == 0 and {c["id"]: c["notice"] for c in out["cases"] if c["id"] in want} == declared, out
    for case, text in want.items():
        code, out = chatlmp(env, spec, "cases", "show", case)
        assert code == 0 and out.get("notice") == text and ("notice" in out) == (text is not None), out
    r = python(env, spec, _SURFACES)
    assert r.returncode == 0, r.stderr[-3000:]
    got = json.loads(r.stdout.splitlines()[-1])
    assert got["listed"] == declared and got["opened"] == want and got["mcp"] == want, got
    assert got["meta"] == want, got  # the declared one set as meta["notice"] when the case loads


def test_doctor_with_no_case_names_how_an_installed_plug_ins_cases_come(env, tmp_path):
    """With no case built and a plug-in installed, doctor offered only the core's `cases fetch` and `cases import`,
    never the plug-in's own way to its cases: it names that now, in the provider's own words (its `reason`)."""
    (tmp_path / "data").mkdir()
    code, doc = chatlmp(dict(env, CHATLMP_DATA=str(tmp_path / "data")), specs("ALPHA"), "doctor", "--no-ui")
    assert code != 0, doc
    [msg] = [m for m in doc["error"]["details"]["problems"] if m.startswith("no case is available")]
    assert "`chatlmp cases fetch`" in msg and "the installed plug-ins' cases (alpha) come their own way" in msg, msg
    assert "alpha-case: a test plug-in's case: nothing to load" in msg, msg


def test_a_number_sent_for_a_text_input_is_taken_as_the_cli_takes_it(env):
    """Over MCP an interval index or an ID sent as a JSON number was refused (`Input should be a valid string`)
    while the CLI's `--interval 7` answered: both take it now, and give the same answer."""
    r = python(env, specs("NOTES"), _MCP)
    assert r.returncode == 0, r.stderr[-3000:]
    pick = json.loads(r.stdout.splitlines()[-1])["pick"]
    assert pick.get("interval") == "7" and pick.get("id") == "9000", pick
    code, cli = chatlmp(env, specs("NOTES"), "notes", "pick", "--interval", "7", "--id", "9000")
    assert code == 0 and (cli["interval"], cli["id"]) == (pick["interval"], pick["id"]), cli
