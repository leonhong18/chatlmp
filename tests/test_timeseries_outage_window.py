"""A time-series outage window is in the inputs' own hour-ending wall time (`timeseries/network.Outage`): an offset on
its start or end was dropped, not applied, so 12:00-05:00 and 12:00+00:00 gave the same outage hours. The core knows
no case's time zone to convert to, so an offset is refused, saying how to write the hour."""
import datetime as dt

import pytest
from pydantic import ValidationError

from chatlmp.timeseries.network import Outage


@pytest.mark.parametrize("field", ["start", "end"])
@pytest.mark.parametrize("stamp", ["2026-07-01T12:00:00-05:00", "2026-07-01T12:00:00+00:00", "2026-07-01T12:00Z"])
def test_an_offset_on_an_outage_window_is_refused(field, stamp):
    with pytest.raises(ValidationError, match="offset"):
        Outage(branch=1, **{field: stamp})


def test_a_wall_time_window_still_reads():
    o = Outage(branch=1, start="2026-07-01T12:00", end="2026-07-01T14:00")
    day = dt.date(2026, 7, 1)
    assert [he for he in range(1, 25) if o.active(day, he)] == [12, 13, 14]
