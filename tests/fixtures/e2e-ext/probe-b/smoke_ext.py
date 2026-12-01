"""A second test-only smoke extension, loaded beside `probe`: it adds a step to probe's own segment."""
NAME = "probe-b"


def register(reg) -> None:
    reg.step("probe_b", lambda s, quick: None, segment="probe", order=451)
