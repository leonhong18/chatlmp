"""The plug-in and the market registry: in-process with test plug-ins, and the gate through the real `chatlmp` CLI
(subprocesses, every Chat LMP path in the sandbox)."""
from __future__ import annotations

import importlib.metadata
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from chatlmp_markets import registry
from conftest import ENV, sandbox_env

M = "chatlmp_markets.plugin"


# ---- the registry, in process ----------------------------------------------------------------------------------
def test_markets_load_in_plugin_order(plugin_set, tmp_path, monkeypatch):
    """A plug-in that requires `markets` and defines no `MARKET` (one that adds only cases, say) is not a market."""
    import fx_beta

    (tmp_path / "fx_cases_only.py").write_text("from chatlmp.plugins import Plugin\n"
                                               "PLUGIN = Plugin(name='cases_only', requires=('markets',))\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    fx_beta.CALLS.clear()
    loaded = plugin_set("fx_cases_only", "fx_beta", M, "fx_alpha", "fx_not_market")
    assert [p.name for p in loaded] == ["markets", "cases_only", "not_market", "nyiso_like", "spp_like"]
    assert registry.ids() == ["nyiso_like", "spp_like"]
    assert registry.get("spp_like").areas[1].id == "SWPW"
    assert registry.owners() == {"nyiso_like": "nyiso_like", "spp_like": "spp_like"}
    assert not hasattr(registry, "without_market")
    registry.markets()
    assert fx_beta.CALLS == [1]  # a lazy MARKET is called once


def test_no_plugins_no_markets(plugin_set):
    assert plugin_set() == []
    assert registry.markets() == {}
    with pytest.raises(KeyError, match="no market 'pjm' is loaded; loaded: none"):
        registry.get("pjm")


def test_a_market_plugin_needs_the_markets_plugin(plugin_set):
    from chatlmp.plugins import PluginError

    with pytest.raises(PluginError, match="requires plug-in 'markets'"):
        plugin_set("fx_alpha")


@pytest.mark.parametrize("module, match", [
    ("fx_wrong_id", "its market's id is 'nyiso_like'"),
    ("fx_bad_type", "MARKET is a dict"),
    ("fx_failing", "MARKET\\(\\) failed: ValueError: bad definition"),
])
def test_bad_market_plugins_are_refused(plugin_set, module, match):
    plugin_set(M, module)
    with pytest.raises(registry.MarketRegistryError, match=match):
        registry.markets()


def test_two_plugins_cannot_define_one_market(plugin_set, tmp_path, monkeypatch):
    (tmp_path / "fx_dup.py").write_text("from chatlmp.plugins import Plugin\nfrom samples import nyiso_like\n"
                                        "PLUGIN = Plugin(name='nyiso_like', requires=('markets',))\n"
                                        "MARKET = nyiso_like()\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    from chatlmp.plugins import PluginError

    with pytest.raises(PluginError, match="two plug-ins are named 'nyiso_like'"):
        plugin_set(M, "fx_alpha", "fx_dup")


def test_the_plugin_record():
    from chatlmp.plugins import resolve

    from chatlmp_markets.plugin import FEATURES, PLUGIN

    assert (PLUGIN.name, PLUGIN.requires) == ("markets", ())
    assert PLUGIN.session_kinds == {}  # the `market` session kind belongs to no shared plug-in
    assert set(FEATURES) == {"markets.registry"} and set(resolve(PLUGIN, "features")) == {"markets.registry"}
    # no case of its own: each market package registers its cases, and no package opens the interconnection cores
    assert not resolve(PLUGIN, "cases") and not resolve(PLUGIN, "built")
    assert PLUGIN.prefixes() == ("chatlmp_markets",)


def test_doctor_inputs_in_process(plugin_set, monkeypatch):
    from chatlmp import inputs

    plugin_set(M, "fx_alpha")
    monkeypatch.setattr(inputs, "_MERGED", None)
    rows, features = inputs.report()
    mine = {r["id"]: r for r in rows if r["plugin"] == "markets"}
    assert set(mine) == {"markets_packages"} and mine["markets_packages"]["present"] is True
    assert features["markets.registry"]["ready"] is True
    assert {k for k, v in features.items() if v.get("plugin") == "markets"} == {"markets.registry"}, features
    monkeypatch.setattr(inputs, "_MERGED", None)


# ---- what doctor tells a reader with no market ------------------------------------------------------------------
REPO = Path(__file__).resolve().parents[3]


def _anchors(page: Path) -> set[str]:
    """GitHub's anchors for a Markdown page's headings (fenced blocks left out), as the core's own inputs test reads them."""
    text = re.sub(r"```.*?```", "", page.read_text(encoding="utf-8"), flags=re.S)
    return {re.sub(r"\s", "-", re.sub(r"[^\w\s-]", "", h.strip().lower())) for h in re.findall(r"^#+\s+(.+)$", text, re.M)}


def test_doctor_links_resolve_from_the_repository_root(plugin_set, monkeypatch):
    """Each input's `<guide>#<doc>` was `chatlmp markets guide#...`, a command and not a link: it is the shared guide's
    path from the repository's root and one of its headings."""
    from chatlmp import inputs

    from chatlmp_markets import plugin

    plugin_set(M, "fx_alpha")
    monkeypatch.setattr(inputs, "_MERGED", None)
    rows, _ = inputs.report()
    mine = [r for r in rows if r["plugin"] == "markets"]
    assert mine
    for r in mine:
        page, _, anchor = r["doc"].partition("#")
        assert page == plugin.DOCS_GUIDE and (REPO / page).is_file(), r["doc"]
        assert anchor in _anchors(REPO / page), f"no heading '#{anchor}' in {page}"
    monkeypatch.setattr(inputs, "_MERGED", None)


def test_with_no_market_doctor_names_the_real_install_route(plugin_set, monkeypatch):
    """The fix named a package spelling no install route reaches (`chatlmp-<market>` alone), and nothing told a reader
    with only ERCOT's package installed that it defines no `markets` market."""
    from chatlmp import inputs

    plugin_set(M)
    monkeypatch.setattr(inputs, "_MERGED", None)
    rows, _ = inputs.report()
    row = next(r for r in rows if r["id"] == "markets_packages")
    assert row["present"] is False
    assert "`uv sync --package chatlmp-<market>`" in row["get"] and "CHATLMP_PLUGINS" in row["get"]
    assert "chatlmp-market-ercot" in row["get"] and "case package" in row["get"]
    monkeypatch.setattr(inputs, "_MERGED", None)


# ---- the gate, through the real CLI ----------------------------------------------------------------------------
CLI = Path(sys.executable).with_name("chatlmp")


def chatlmp(*args: str, plugins: str | None) -> tuple[int, dict]:
    extra = {} if plugins is None else {"CHATLMP_PLUGINS": plugins}
    env = sandbox_env(**extra)
    if plugins is None:
        env.pop("CHATLMP_PLUGINS", None)  # discovery through the entry points
    p = subprocess.run([str(CLI), *args], env=env, capture_output=True, text=True, timeout=300)
    return p.returncode, json.loads(p.stdout) if p.stdout.strip() else {}


def report(code: int, d: dict) -> dict:
    """doctor's report: the top level when it is ok, else the error's details. The sandbox has no case, so doctor
    may report that (and only that) as its problem; everything else must be fine."""
    body = d if "plugins" in d else d["error"]["details"]
    allowed = ("no case is available", "is not on PATH")
    assert all(any(a in p for a in allowed) for p in body.get("problems", [])), body.get("problems")
    assert code == 0 or d["error"]["code"] == "unavailable", (code, d)
    return body


def names(doctor: dict) -> list[str]:
    return [p["name"] for p in doctor["plugins"]]


def test_doctor_lists_markets_when_it_is_the_only_plugin():
    d = report(*chatlmp("doctor", plugins=M))
    assert names(d) == ["markets"]
    assert {k for k, v in d["features"].items() if v["plugin"] == "markets"} == {"markets.registry"}
    assert {i["id"] for i in d["inputs"] if i["plugin"] == "markets"} == {"markets_packages"}
    assert d["data"]["dir"] == ENV["CHATLMP_DATA"] and d["data"]["settings_file"] is None


def test_commands_still_work_with_markets():
    code, d = chatlmp("commands", plugins=M)
    assert code == 0 and d["commands"]
    assert {c.get("plugin", "core") for c in d["commands"]} == {"core", "markets"}
    mine = sorted(c["command"] for c in d["commands"] if c.get("plugin") == "markets")
    assert mine == sorted([f"markets {n}" for n in ("list", "decompose", "constraints", "losses", "sf", "nodes",
                                                    "backcast", "params", "mitigation", "guide",
                                                    "verify", "fetch", "build")])  # M9's ops, M11's, the guide, the
                                                    # verifier, the data release's fetch and build


def test_empty_plugin_list_leaves_markets_out():
    d = report(*chatlmp("doctor", plugins=""))
    assert names(d) == []
    assert not [k for k, v in d["features"].items() if v["plugin"] == "markets"]


def test_entry_point_discovery_loads_markets():
    d = report(*chatlmp("doctor", plugins=None))
    assert "markets" in names(d)
    mk = next(p for p in d["plugins"] if p["name"] == "markets")
    assert mk["source"] == "entry point 'markets'" and mk["module"] == M
