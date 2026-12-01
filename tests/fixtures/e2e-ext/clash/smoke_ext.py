"""A test-only smoke extension that registers a segment `probe` already registered (tests/test_e2e_segments.py)."""
NAME = "clash"


def register(reg) -> None:
    reg.segment("probe", 1)
