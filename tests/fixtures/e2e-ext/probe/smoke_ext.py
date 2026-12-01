"""A test-only smoke extension (tests/test_e2e_segments.py): a segment of its own, a step in a core segment, a viewport
row and a welcome section."""
from smoke import Registry

NAME = "probe"


def _probe(s, quick) -> None:
    s.checks["probe"] = {"quick": quick}


def register(reg: Registry) -> None:
    reg.segment("probe", 5, workers=3)
    reg.step("probe", _probe, segment="probe", order=450, modes=("imports",),
             checks=lambda c, check: check(lambda: c["probe"]["quick"] is False, "probe ran quick"))
    reg.step("probe_shell", _probe, segment="shell_pages", order=95, gate=lambda s: "never here")
    reg.viewport(15, case="probe_case", tool="solve")
    reg.welcome_section(5, "Probe section")
