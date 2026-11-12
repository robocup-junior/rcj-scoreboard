"""P-C21: Shift-click range selection (static/js/calendar_range.js, run with node)."""

import json
import shutil
import subprocess

import pytest
from django.conf import settings

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def run_js(expression: str):
    script = (
        f"const R = require({json.dumps(str(settings.BASE_DIR / 'static/js/calendar_range.js'))});"
        f"console.log(JSON.stringify({expression}));"
    )
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    return json.loads(out.stdout)


def test_shift_click_selects_the_rectangle_between_two_items():
    # Four tables, one day: T1 09:00 then T4 11:00 selects T1-T4 between 09:00 and 11:30.
    found = run_js(
        """(() => {
          const P = (t) => R.position(0, t, 4);
          const items = [
            {key: 'a', pos: P(0), start: 540, end: 570},   // T1 09:00 (the anchor)
            {key: 'b', pos: P(1), start: 600, end: 630},   // T2 10:00
            {key: 'c', pos: P(2), start: 660, end: 690},   // T3 11:00 inside
            {key: 'd', pos: P(3), start: 660, end: 690},   // T4 11:00 (the clicked one)
            {key: 'late', pos: P(2), start: 720, end: 750}, // after 11:30
            {key: 'early', pos: P(1), start: 480, end: 520}, // before 09:00
            {key: 'lane', pos: P(-1), start: 600, end: 630}, // the Events lane, left of T1
          ];
          return R.rangeBetween(items[0], items[3], items);
        })()"""
    )
    assert sorted(found) == ["a", "b", "c", "d"]


def test_the_range_works_in_either_direction_and_across_days():
    found = run_js(
        """(() => {
          const P = (d, t) => R.position(d, t, 2);
          const items = [
            {key: 'x', pos: P(0, 1), start: 600, end: 660},  // day 1, T2
            {key: 'y', pos: P(1, 0), start: 600, end: 660},  // day 2, T1
            {key: 'z', pos: P(1, 1), start: 600, end: 660},  // day 2, T2: right of y, outside
            {key: 'm', pos: P(0, -1), start: 600, end: 660}, // day 1 Events lane: left of x, outside
          ];
          return R.rangeBetween(items[1], items[0], items);
        })()"""
    )
    assert sorted(found) == ["x", "y"]


def test_the_hint_line_and_the_script_are_on_the_calendar(host_client, tournament):
    from django.urls import reverse

    html = host_client.get(
        reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert "Shift-click selects everything between two items" in html
    assert "js/calendar_range.js" in html
