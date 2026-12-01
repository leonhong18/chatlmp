"""Pytest wrapper for the headless smoke test (needs `scripts/dev` running)."""
import os
import urllib.request

import pytest

COMPONENT = "product"  # tests/components.py


def _up() -> bool:
    try:
        return urllib.request.urlopen(os.environ.get("CHATLMP_UI_URL", "http://127.0.0.1:5180") + "/api/health", timeout=2).status == 200
    except OSError:
        return False


@pytest.mark.e2e
def test_smoke_all_tools_and_themes():
    if not _up():
        pytest.skip("dev servers not running (scripts/dev)")
    from smoke import check_full, run

    out = run(quick=False)
    assert not out["errors"], out["errors"][:5]
    assert not out["external_requests"], out["external_requests"][:5]
    problems = check_full(out)
    assert not problems, problems
