"""The smoke test's segment registry (tests/e2e/smoke.py, docs/testing.md "Smoke segments"): the core registers only
public segments, an extension (CHATLMP_E2E_EXT, several at once) adds its own and may join a core segment, two owners
of one name are refused naming both, the shard plan and worker pools come from the segments' declarations, and
`check_full` applies a step's checks only where it ran. No browser and no server: nothing here drives the UI."""
import importlib
import os
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("playwright")

COMPONENT = "product"  # tests/components.py
ROOT = Path(__file__).resolve().parents[1]
E2E = ROOT / "tests" / "e2e"
FIX = ROOT / "tests" / "fixtures" / "e2e-ext"
CORE_SEGMENTS = ["shell_pages", *(f"tools:{t}-{m}" for t, m in [
    ("thermal", "dark"), ("thermal", "light"), ("livewire", "dark"), ("livewire", "light"), ("transit", "light"),
    ("transit", "dark")]), "edit_list", "build", "map_pushes", "timeseries_inputs", "imports", "overviews"]


@pytest.fixture(scope="module")
def smoke():
    sys.path.insert(0, str(E2E))  # as tests/e2e/conftest.py does: the extensions import the harness as `smoke`
    try:
        return importlib.import_module("smoke")
    finally:
        sys.path.remove(str(E2E))


def test_the_core_alone_registers_only_public_segments(smoke):
    reg = smoke.build_registry([])
    assert reg.segment_order() == CORE_SEGMENTS
    assert {t.owner for t in reg.steps.values()} == {"core"} and not reg.extensions
    assert [(r.case, r.view) for r in reg.viewport_rows] == [("texas2k", None), (None, "runs")]
    assert reg.welcome_sections == []
    assert all(seg.workers == 0 for seg in reg.segments.values())  # nothing in the core asks for the spare pool


def test_unset_or_empty_loads_no_extension(smoke):
    """The core alone unless the variable names an extension: a checkout that holds one loads it only when named."""
    assert smoke.ext_sources(None) == [] and smoke.ext_sources("") == []
    a, b = FIX / "probe", FIX / "probe-b"
    assert smoke.ext_sources(os.pathsep.join([str(a), str(b), str(a), ""])) == [a, b]  # in order, once each


def test_two_extensions_load_and_one_joins_the_others_segment(smoke):
    reg = smoke.build_registry([FIX / "probe", FIX / "probe-b"])
    assert [e["name"] for e in reg.extensions] == ["probe", "probe-b"]
    assert [t.name for t in reg.steps_of("probe")] == ["probe", "probe_b"]
    assert "probe_shell" in [t.name for t in reg.steps_of("shell_pages")]
    assert reg.segments["probe"].owner == "probe" and reg.steps["probe_b"].owner == "probe-b"
    assert [t.name for t in smoke.select(reg, mode="imports")] == ["probe", "imports"]  # probe_b lists no mode
    plan = smoke.plan_shards(2, reg)
    assert sorted(n for b in plan for n in b) == sorted(CORE_SEGMENTS + ["probe"])
    workers = smoke.worker_split(2, 10, reg)  # probe reserves 3 on top of its floor; nothing asks for the rest
    assert workers[next(i for i, b in enumerate(plan) if "probe" in b)] == 4 and sum(workers) == 5


def test_two_owners_of_one_segment_are_refused_naming_both(smoke):
    with pytest.raises(smoke.SegmentConflict, match='segment "probe" is registered by both probe and clash'):
        smoke.build_registry([FIX / "probe", FIX / "clash"])
    with pytest.raises(smoke.SegmentConflict, match='segment "shell_pages" is registered by both core and probe'):
        reg = smoke.Registry()
        smoke.register_core(reg)
        reg.owner = "probe"
        reg.segment("shell_pages", 1)
    with pytest.raises(smoke.SegmentConflict, match='joins segment "probe", which nothing registered'):
        smoke.build_registry([FIX / "probe-b"])  # its segment's owner is not loaded (or loads after it)
    with pytest.raises(smoke.SegmentConflict, match="holds no smoke_ext.py"):
        smoke.build_registry([FIX])


def test_check_full_applies_a_steps_checks_only_where_it_ran(smoke):
    reg = smoke.build_registry([FIX / "probe"])
    console = {"app": [], "gpu_notices": 0, "provoked": []}
    skipped = {t.name: "absent" for t in reg.steps.values() if t.owner == "core"}
    assert smoke.check_full({"checks": {"probe": {"quick": False}}, "console": console, "skipped": skipped}, reg) == []
    problems = smoke.check_full({"checks": {}, "console": console, "skipped": {**skipped}}, reg)
    assert len(problems) == 1 and problems[0].startswith("probe ran quick: KeyError")  # ran, its key is missing
    assert smoke.check_full({"checks": {}, "console": console, "skipped": {**skipped, "probe": "no data"}}, reg) == []
    # without the extension its checks are not the core's to make
    core = smoke.build_registry([])
    none = {t.name: "absent" for t in core.steps.values()}
    assert smoke.check_full({"checks": {}, "console": console, "skipped": none}, core) == []


def test_the_plan_reads_the_environment_and_a_conflict_stops_it(env, tmp_path):
    def plan(value: str | None) -> subprocess.CompletedProcess:
        e = {k: v for k, v in env.items() if k != "CHATLMP_E2E_EXT"}
        if value is not None:
            e["CHATLMP_E2E_EXT"] = value
        return subprocess.run([sys.executable, str(E2E / "smoke.py"), "--plan", "2", "--workers", "6"], cwd=tmp_path,
                              env=e, capture_output=True, text=True, timeout=120)

    for value in ("", None):  # set and empty, or unset: the core alone
        core = plan(value)
        assert core.returncode == 0, core.stderr
        lines = [ln.split() for ln in core.stdout.splitlines()]
        assert [ln[0] for ln in lines] == ["1", "2"] and sum(int(ln[1]) for ln in lines) == 2
        assert sorted(n for ln in lines for n in ln[2:]) == sorted(CORE_SEGMENTS), value
    both = plan(os.pathsep.join([str(FIX / "probe"), str(FIX / "probe-b")]))
    assert both.returncode == 0 and "probe" in both.stdout.split()
    clash = plan(os.pathsep.join([str(FIX / "probe"), str(FIX / "clash")]))
    assert clash.returncode == 2 and 'segment "probe" is registered by both probe and clash' in clash.stderr
