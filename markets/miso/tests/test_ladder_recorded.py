"""Rungs E0, E1 and E2 on recorded days. MISO's terms forbid automated access, so nothing downloads its files and each
rung skips with its reason until a person files them by hand (`chatlmp miso import`). On a filled archive the test is the
run's verdict, judged as `markets backcast` judges a window (`run.run_rung`: a hard bar, any day's own reason, E2's
left-out hours): E0 must pass, and E1 and E2, report-only, must not fail (null is "not checked"). The hard bars alone
(`board.ok`) would pass days the op refuses."""
from __future__ import annotations

import pytest

from chatlmp_miso.backcast import ladder
from chatlmp_miso.backcast.data import MisoData
from chatlmp_miso.backcast.run import absent_reason, run_rung


@pytest.mark.parametrize("rung", ["E0", "E1", "E2"])
def test_rung_on_recorded_days(rung):
    reason = absent_reason(rung)
    if reason:
        pytest.skip(reason)
    result = run_rung(rung)
    assert result.days
    assert result.ok is not False, result.reasons
    if rung == "E0":
        assert result.ok is True, result.notes  # E0's own checks always have something to test on a filed day
    assert set(result.report_only) == set(ladder.report_only(rung))


def test_the_recorded_rungs_have_a_skip_reason_on_an_empty_archive(tmp_path):
    data = MisoData(tmp_path / "none", tmp_path / "none-masked", tmp_path / "results")
    for rung in ("E0", "E1", "E2"):
        assert "chatlmp miso import" in absent_reason(rung, data)
