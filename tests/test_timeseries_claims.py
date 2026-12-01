"""What the time series' hour rows say about wind and solar: `wind_mw` and `solar_mw` are the MW available to
the dispatch, and the dispatched MW stand beside them, so a curtailed hour cannot be read as the hour's output."""
from pathlib import Path

import pytest

COMPONENT = "docs"  # tests/components.py
EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "timeseries" / "texas2k-day.csv"


def test_a_curtailed_hour_shows_available_and_dispatched_wind(texas):
    """Texas2k, the bundled day with every area's load at 60% (`load_scale` edits), hour ending 3: the dispatch
    curtails more than half the available wind (the finder measured 6,741 MW available, 3,114 MW dispatched), and the
    row said only `wind_mw: 6740.7`, with no description, so an agent reported it as the hour's wind output."""
    from chatlmp.agent.ops import get, run_op
    from chatlmp.model.case import BUS_AREA

    edits = [{"op": "load_scale", "area": int(a), "factor": 0.6} for a in sorted(set(texas.bus[:, BUS_AREA]))]
    out = run_op("timeseries", {"case": "texas2k", "inputs": str(EXAMPLE), "hours": [3], "contingencies": "none",
                                "edits": edits})
    h = out["hours"][0]
    assert h["solver_status"] == "Optimal", h
    assert h["wind_dispatch_mw"] < 0.9 * h["wind_mw"], h  # curtailed: dispatched below available
    assert 0 <= h["solar_dispatch_mw"] <= h["solar_mw"] + 1e-6, h
    hours = get("timeseries").output.model_fields["hours"].description
    assert "available" in hours and "wind_dispatch_mw" in hours, hours


@pytest.mark.parametrize("column", ["wind_mw", "solar_mw", "wind_dispatch_mw", "solar_dispatch_mw"])
def test_the_time_series_page_defines_the_wind_and_solar_columns(column):
    text = (Path(__file__).resolve().parents[1] / "docs" / "timeseries.md").read_text()
    assert f"`{column}`" in text, f"docs/timeseries.md does not define {column}"
