"""The core's own inputs (`chatlmp.inputs`: the map's basemap) and what `doctor` and an unavailable case tell the user
to read: pages of the core's own docs, never a plug-in's guide, which a public core does not ship.

A plug-in's inputs name their guide themselves (`Need.guide`, a page in the source repository of the package that
added it); the core has no page it could default them to. Runs with the core alone (`CHATLMP_PLUGINS=`) as well.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from chatlmp import inputs, plugins
from chatlmp.inputs import Need

import components

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
PAGE = re.compile(r"\bdocs/[\w./-]+\.md\b")  # a docs page named by its path from the repository's root


def _anchors(page: Path) -> set[str]:
    """GitHub's anchors for a Markdown page's headings (fenced blocks left out)."""
    text = re.sub(r"```.*?```", "", page.read_text(), flags=re.S)
    return {re.sub(r"\s", "-", re.sub(r"[^\w\s-]", "", h.strip().lower())) for h in re.findall(r"^#+\s+(.+)$", text, re.M)}


def _core_page(rel: str) -> bool:
    """Whether a path from the repository's root is a page of the core's own docs."""
    page = (ROOT / rel).resolve()
    return page.is_file() and page.is_relative_to(DOCS.resolve())


def test_the_cores_inputs_point_at_its_own_docs():
    """The basemap's `doc` once came from the core's default guide, a plug-in's page the public core does not ship."""
    assert inputs.CORE_NEEDS
    for n in inputs.CORE_NEEDS:
        assert _core_page(n.guide), f"{n.id}: {n.guide} is not a page of the core's docs"
        assert n.doc in _anchors(ROOT / n.guide), f"{n.id}: no heading '#{n.doc}' in {n.guide}"


def test_the_core_has_no_default_guide_for_a_plugins_input():
    """A Need without its own guide used to take a plug-in's guide by default: now it must name one."""
    with pytest.raises(TypeError):
        Need("x_input", "x", "local", lambda: Path("nowhere"), lambda: [], "get it", "x", ("x",))  # type: ignore[call-arg]
    n = Need("x_input", "x", "local", lambda: Path("nowhere"), lambda: [], "get it", "x", ("x",), guide="docs/x.md")
    assert n.guide == "docs/x.md"


def test_doctors_rows_name_each_inputs_own_page():
    rows, _ = inputs.report()
    core = [r for r in rows if r["plugin"] == plugins.CORE]
    assert core and all(r["doc"] == f"{n.guide}#{n.doc}" for r, n in zip(core, inputs.CORE_NEEDS))
    assert all(_core_page(r["doc"].partition("#")[0]) for r in core), [r["doc"] for r in core]


def _row(nid: str, guide: str, present: bool, needed_for: list[str]) -> dict:
    return {"id": nid, "present": present, "doc": f"{guide}#{nid}", "missing": [] if present else [nid], "get": "",
            "name": nid, "kind": "local", "path": "", "needed_for": needed_for, "improves": [], "without": "",
            "plugin": "x"}


def test_doctor_names_each_missing_inputs_own_page(monkeypatch):
    """With every input here and a feature waiting for its build, doctor named one fixed plug-in guide, whatever the
    feature's package; it names that feature's own inputs' pages now, and each missing input's page otherwise. Any
    other page it names is one of the core's docs."""
    from chatlmp.agent.ops import run_op

    feats = {"x_feature": {"title": "x", "ready": False, "missing": [], "degraded_without": [], "plugin": "x"}}
    rows = [_row("x_input", "docs/x-guide.md", True, ["x_feature"]), _row("y_input", "docs/y-guide.md", True, [])]
    monkeypatch.setattr(inputs, "report", lambda: (rows, feats))
    nxt = run_op("doctor", {"ui": False})["next"]
    assert any(n.startswith("docs/x-guide.md: how to build each feature not ready") for n in nxt), nxt
    pages = {p for n in nxt for p in PAGE.findall(n)}
    assert all(p == "docs/x-guide.md" or _core_page(p) for p in pages), nxt
    rows[1]["present"] = False
    nxt = run_op("doctor", {"ui": False})["next"]
    assert any(n.startswith("docs/y-guide.md: how to get each missing input") for n in nxt), nxt


def test_core_messages_name_only_the_cores_own_pages():
    """The hints the core prints (an unavailable case's fix, doctor's next steps, an API refusal) once named a plug-in's
    guide: every docs page a core module names is a page of the core's own docs."""
    found = []
    for comp in components.ORDER:
        for path in sorted(components.portion(comp).rglob("*.py")):
            text = path.read_text()
            found += [f"{path.relative_to(ROOT)}:{text.count(chr(10), 0, m.start()) + 1}: {m.group()}"
                      for m in PAGE.finditer(text) if not _core_page(m.group())]
    assert not found, "a core module names a page the core's docs do not have:\n" + "\n".join(found)
