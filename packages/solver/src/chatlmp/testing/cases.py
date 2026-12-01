"""Case availability for tests, KeyError-safe: a case no loaded plug-in registers (`CHATLMP_PLUGINS=` runs the core
alone) is unavailable, so its tests skip instead of failing. Import after the sandbox has started (the conftest)."""
from __future__ import annotations


def available(case_id: str) -> tuple[bool, str]:
    """Whether a case is built, and why not; a case no loaded plug-in registers is not."""
    from chatlmp.cases import get_provider

    try:
        return get_provider(case_id).available()
    except KeyError:
        return False, "not registered (its plug-in is not loaded)"


def have(case_id: str) -> bool:
    return available(case_id)[0]


def need(case_id: str):
    """The case, loaded; the test skips when it is not built or not registered."""
    import pytest

    from chatlmp.cases import load_case

    ok, why = available(case_id)
    if not ok:
        pytest.skip(f"{case_id} not available: {why}")
    return load_case(case_id)


def plugin_cases(kind: str | None = None) -> list[str]:
    """The ids of the cases the loaded plug-ins register, built or not; `kind` keeps the grids ("grid") or the cases
    with no network ("market", a provider's `kind`)."""
    from chatlmp import cases, plugins

    return [p.id for p in cases.providers() if cases.owner(p.id) != plugins.CORE
            and (kind is None or getattr(p, "kind", "grid") == kind)]


def market_cases() -> list[str]:
    """The registered cases with no network (a provider's `kind = "market"`): every network command refuses them."""
    from chatlmp import cases

    return [p.id for p in cases.providers() if getattr(p, "kind", "grid") == "market"]
