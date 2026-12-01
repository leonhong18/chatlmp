"""The `caiso` plug-in: the market registry in process, and `chatlmp doctor` through the real CLI (subprocesses, every
Chat LMP path in the sandbox)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import ENV, PLUGINS, sandbox_env

CLI = Path(sys.executable).with_name("chatlmp")


def test_the_plugin_record():
    from chatlmp_caiso.plugin import FEATURES, PLUGIN

    assert (PLUGIN.name, PLUGIN.requires) == ("caiso", ("markets",))
    assert set(FEATURES) == {"caiso.market", "caiso.network"}
    assert [p.id for p in PLUGIN.cases] == ["caiso-osm", "caiso-ac-osm"] and set(PLUGIN.built) == {"caiso.network"}
    assert PLUGIN.session_kinds == {}


def test_every_doctor_link_resolves_from_the_repository_root():
    """doctor prints `<guide>#<anchor>` for each input: the page exists from the repository root and has the heading."""
    import re

    from chatlmp_caiso.plugin import _needs

    root = Path(__file__).resolve().parents[3]  # markets/caiso/tests -> the repository root
    for n in _needs():
        page = root / n.guide
        assert page.is_file(), n.guide
        slugs = {re.sub(r"[^a-z0-9 -]", "", h.lower()).strip().replace(" ", "-")
                 for h in re.findall(r"^#+ (.+)$", page.read_text(), re.M)}
        assert n.doc in slugs, (n.id, n.doc, sorted(slugs))


def test_the_registry_finds_the_market(plugin_set):
    from chatlmp_markets import registry

    from chatlmp_caiso.market import MARKET

    loaded = plugin_set(*PLUGINS.split(","))
    assert [p.name for p in loaded] == ["markets", "caiso"]
    assert registry.ids() == ["caiso"] and registry.get("caiso") is MARKET
    assert registry.owners() == {"caiso": "caiso"}


def test_caiso_needs_the_markets_plugin(plugin_set):
    from chatlmp.plugins import PluginError

    with pytest.raises(PluginError, match="requires plug-in 'markets'"):
        plugin_set("chatlmp_caiso.plugin")


def test_doctor_inputs_in_process(plugin_set):
    from chatlmp import inputs

    plugin_set(*PLUGINS.split(","))
    rows, features = inputs.report()
    mine = {r["id"]: r for r in rows if r["plugin"] == "caiso"}
    assert mine["caiso_params"]["present"] is True
    assert features["caiso.market"]["ready"] is True and features["caiso.market"]["plugin"] == "caiso"
    assert features["markets.registry"]["ready"] is True


def test_the_data_roots_follow_the_cores_data_folder_not_the_working_directory(plugin_set, monkeypatch, tmp_path):
    """With $CHATLMP_DATA unset (a default install), CAISO's files, E2 results and node registry follow the core's data
    folder (`chatlmp.config.DATA`), as every other market's do, never `./data` of whatever folder the command ran from.
    Doctor's `caiso_files` row shows where it looks. In process only, so
    nothing outside the sandbox is touched: `config.DATA` here is the sandbox's, fixed when the core was imported."""
    from chatlmp import config, inputs

    from chatlmp_caiso import files as F
    from chatlmp_caiso.backcast import provider as P

    for k in ("CHATLMP_DATA", P.FILES_ENV, P.RESULTS_ENV, P.NODES_ENV):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.chdir(tmp_path)
    base = Path(config.DATA) / "caiso"  # the package's own folder, never the release asset's <data>/markets/caiso
    d = P.CaisoData()
    assert (d.files_dir(), d.results_root(), P.nodes_root()) == (base / "files", base / "backcast", base / "nodes")
    assert d.archive() is None  # nothing is downloaded: the files are yours
    # results read from your files name OASIS's terms code; the cited parameter tables name none
    assert list(d.terms("prices", sources=["rtd_lmp"])) == list(d.terms()) == [F.TERMS_CODE] and not d.terms("params")
    plugin_set(*PLUGINS.split(","))
    rows, _ = inputs.report()
    row = next(r for r in rows if r["id"] == "caiso_files")
    assert row["path"] == str(base / "files") and Path(row["path"]).is_absolute(), row
    assert not list(tmp_path.iterdir())
    monkeypatch.setenv("CHATLMP_DATA", str(tmp_path / "elsewhere"))  # set later, the variable still wins
    assert d.files_dir() == tmp_path / "elsewhere" / "caiso" / "files"


def test_the_default_run_says_how_many_real_file_tests_it_did_not_run():
    """The real-file tier skips unless $CHATLMP_CAISO_REAL_FILES is set; the default run's summary counts the real-file
    tests not run and gives the command that runs them, beyond the per-test skip reasons."""
    import re

    env = sandbox_env()
    env.pop("CHATLMP_CAISO_REAL_FILES", None)
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_real_files.py"],
                       capture_output=True, text=True, timeout=300, env=env, cwd=str(Path(__file__).resolve().parents[1]))
    assert p.returncode == 0, p.stdout[-2000:]
    n = int(re.search(r"(\d+) skipped", p.stdout).group(1))
    assert f"real-file tier: {n} tests not run ($CHATLMP_CAISO_REAL_FILES is unset)" in p.stdout, p.stdout[-1500:]
    assert ("CHATLMP_CAISO_REAL_FILES=<folder of your OASIS downloads> uv run --package chatlmp-caiso pytest "
            "markets/caiso/tests -m real_files") in p.stdout


def test_a_broken_table_shows_in_doctor(monkeypatch, tmp_path):
    from chatlmp_caiso import tables

    (tmp_path / "x.csv").write_text("key,value\n")
    monkeypatch.setattr(tables, "params_dir", lambda: tmp_path)
    assert tables.missing() and "do not load" in tables.missing()[0]
    monkeypatch.setattr(tables, "params_dir", lambda: tmp_path / "none")
    assert tables.missing() == ["params/*.csv (the CAISO parameter tables)"]


def doctor(plugins: str | None) -> dict:
    env = sandbox_env(**({} if plugins is None else {"CHATLMP_PLUGINS": plugins}))
    if plugins is None:
        env.pop("CHATLMP_PLUGINS", None)  # discovery through the entry points
    p = subprocess.run([str(CLI), "doctor"], env=env, capture_output=True, text=True, timeout=300)
    d = json.loads(p.stdout)
    body = d if "plugins" in d else d["error"]["details"]
    # the sandbox has no case, so doctor may report that (and only that) as its problem
    allowed = ("no case is available", "is not on PATH")
    assert all(any(a in x for a in allowed) for x in body.get("problems", [])), body.get("problems")
    assert p.returncode == 0 or d["error"]["code"] == "unavailable", (p.returncode, d)
    assert body["data"]["dir"] == ENV["CHATLMP_DATA"] and body["data"]["settings_file"] is None
    return body


def test_doctor_lists_the_market():
    d = doctor(PLUGINS)
    assert [p["name"] for p in d["plugins"]] == ["markets", "caiso"]
    features = {k: v for k, v in d["features"].items() if v["plugin"] == "caiso"}
    assert set(features) == {"caiso.market", "caiso.network"} and features["caiso.market"]["ready"] is True
    assert features["caiso.network"]["ready"] is False  # no release asset in the sandbox
    inputs = {i["id"]: i for i in d["inputs"]}
    assert inputs["caiso_params"]["present"] is True and inputs["caiso_params"]["plugin"] == "caiso"
    assert inputs["markets_packages"]["present"] is True  # a market plug-in is loaded
    assert d["features"]["markets.registry"]["ready"] is True
    # doctor names CAISO's files folder, its variable and how to fill it, and says what is missing; here the sandbox has
    # none, so the row is absent, not silent. No archive is listed: the package downloads nothing
    files = inputs["caiso_files"]
    assert files["path"] == str(Path(ENV["CHATLMP_DATA"]) / "caiso" / "files"), files
    assert files["present"] is False and "CHATLMP_CAISO_FILES" in files["get"] and files["missing"], files
    assert "chatlmp caiso import --files" in files["get"] and "caiso_archive" not in inputs


def test_entry_point_discovery_loads_caiso():
    d = doctor(None)
    names = {p["name"] for p in d["plugins"]}
    assert {"markets", "caiso"} <= names
    mine = next(p for p in d["plugins"] if p["name"] == "caiso")
    assert mine["source"] == "entry point 'caiso'" and mine["module"] == "chatlmp_caiso.plugin"
