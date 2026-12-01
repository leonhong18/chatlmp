"""SPP's market rules, each read from SPP's tariff, Protocols and public reports.

Each module states its source sections and what the shared engine (chatlmp-markets' clearing core, reserve framework,
runs and back-cast harness) must provide. What the
frozen interfaces (interface version 1) already support is implemented and read from the parameter tables; the rest
is a named stub that raises `NotYetSupported` with what it is waiting for.
"""
from __future__ import annotations


class NotYetSupported(NotImplementedError):
    """A rule that needs a shared-engine feature or a data adapter that does not exist yet."""

    def __init__(self, rule: str, needs: str):
        super().__init__(f"spp rule {rule!r} is a stub: it needs {needs}")
        self.rule = rule
        self.needs = needs


__all__ = ["NotYetSupported"]
