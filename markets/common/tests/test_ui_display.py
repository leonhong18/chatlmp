"""What the Markets view writes for a time or a quantity (frontend-ext/display.ts), run under plain Node, which strips
the module's types itself (Node 22 or later); and the panels held to using it.

The module has no imports, so its rules run without the core's frontend; the panels that use them are checked by the
core's typecheck (tests/test_ui_markets.py) and, for the one line each rule is about, by their source text here.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
EXT = ROOT / "frontend-ext"
NODE = shutil.which("node")

needs_node = pytest.mark.skipif(NODE is None, reason="no `node` on PATH (Node 22 or later runs display.ts as it is)")


def run(expr: str) -> object:
    """Evaluate `expr` with display.ts's exports in scope; return its JSON value."""
    code = (f"import * as D from {json.dumps((EXT / 'display.ts').as_uri())};\n"
            f"process.stdout.write(JSON.stringify(((D) => {expr})(D)))")
    p = subprocess.run([NODE, "--input-type=module", "-e", code], capture_output=True, text=True, timeout=60,
                       env={"PATH": str(Path(NODE).parent), "TZ": "UTC"}, stdin=subprocess.DEVNULL)
    assert p.returncode == 0, p.stderr[-2000:]
    return json.loads(p.stdout)


# ---- a requirement's quantity is written with its own precision unless it is in MW --------------------------------
@needs_node
def test_a_fraction_requirement_keeps_its_decimals():
    """The Reserves panel wrote every numeric quantity with F.mw (0 decimals), so CAISO's imbalance deployment
    factor 0.45 (unit `fraction`, CAISO's rules table) read `0 fraction`."""
    got = run("[D.quantityDigits(0.45, 'fraction'), D.quantityDigits(0.125, 'share'), D.quantityDigits(1500, 'MW'),"
              " D.quantityDigits(812.4, 'MW'), D.quantityDigits(3, 'count'), D.quantityDigits(0.1 + 0.2, null)]")
    assert got == [2, 3, 0, 0, 0, 1]


def test_the_reserves_panel_formats_a_quantity_by_its_unit():
    src = (EXT / "panels" / "reserves.tsx").read_text()
    assert "F.mw(x.quantity)" not in src
    assert re.search(r"F\.num\(x\.quantity, quantityDigits\(x\.quantity, x\.unit\)\)", src)


# ---- an interval is labelled by its end, hour-ending style ---------------------------------------------------------
@needs_node
def test_the_interval_that_closes_the_day_reads_24_00():
    """IESO's last interval of 2026-11-08 ends 2026-11-09T05:00Z, midnight EST: it read `00:00`, the first hour
    of the day, on the day it closes."""
    assert run("D.endClock('2026-11-09T05:00:00+00:00', 'America/Toronto')") == "24:00"
    assert run("D.endClock('2026-11-08T06:00:00+00:00', 'America/Toronto')") == "01:00"
    assert run("D.endClock('2026-11-08T17:15:00+00:00', 'America/Los_Angeles')") == "09:15"


@needs_node
def test_the_hour_a_fall_back_day_has_twice_reads_apart():
    """The same rule on a fall-back day: NYISO's 2026-11-01 has 25 intervals and two read `01:00`."""
    ends = ["2026-11-01T05:00:00+00:00", "2026-11-01T06:00:00+00:00", "2026-11-01T07:00:00+00:00"]
    assert run(f"D.endLabels({json.dumps(ends)}, 'America/New_York')") == ["01:00 EDT", "01:00 EST", "02:00"]


@needs_node
def test_the_filter_boxes_stop_at_what_the_ops_take():
    """A filter over 128 characters came back as a 400 refusal that replaced the Prices panel and its filter
    box (only changing day or market recovered it). Each box stops at its op's own max_length."""
    from chatlmp_markets.commands.markets import ConstraintsIn, DecomposeIn

    want = {"location": DecomposeIn.model_fields["location"].metadata, "constraint": ConstraintsIn.model_fields["constraint"].metadata}
    limits = {k: next(m.max_length for m in v if hasattr(m, "max_length")) for k, v in want.items()}
    assert run("D.FILTER_MAX") == limits == {"location": 128, "constraint": 200}
    assert "maxLength={FILTER_MAX.location}" in (EXT / "panels" / "prices.tsx").read_text()
    assert "maxLength={FILTER_MAX.constraint}" in (EXT / "panels" / "constraints.tsx").read_text()


@needs_node
def test_the_day_picker_is_off_exactly_on_the_panels_that_ignore_the_day():
    """The Scoreboard asks for the newest days and never sends the picked day, while the header still offered
    one. DAYLESS must be exactly the panels markets.tsx renders without the day."""
    src = (EXT / "markets.tsx").read_text()
    rendered = dict(re.findall(r"case '(\w+)': return <\w+Panel ([^/]*)/>", src))
    assert rendered, "the Panel switch was not found"
    without_day = sorted(k for k, v in rendered.items() if "day={day}" not in v)
    assert sorted(run("D.DAYLESS")) == without_day == ["scoreboard"]
    assert "<DayPick m={m} panel={activePanel.value} />" in src and "DAYLESS.includes(props.panel)" in src


def test_the_prices_panel_says_interval_ending():
    src = (EXT / "panels" / "prices.tsx").read_text()
    assert "endLabels(d.intervals, m.display_tz)" in src
    assert "Locations at " not in src and "Locations, interval ending " in src
    assert "aside={`interval ending, " in src
