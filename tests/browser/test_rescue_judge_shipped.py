"""The shipped Line 2027 judge screen (no stretch loop in its Run flow): the Stretches tile says which
stretch the Stretch and Evaczone groups show and write to."""

import re

from playwright.sync_api import expect

from rescue.tests.factories import RescueMapFactory
from rescue.tests.judge_views_helpers import saved
from rescue.tests.line_map_helpers import DESIGNS, line_doc
from tests.browser.judge_pages import FRESH, open_page


def _zone_last():
    """Three stretches (checkpoints on the 2nd and 4th tile), the evacuation zone on the last."""
    marks = {(1, 0): {"checkpoint": True}, (3, 0): {"checkpoint": True}}
    marks[4, 0] = {"zone_entrance": "south"}
    document = line_doc(
        ["t0* t1 t2 t3 t4", ". . . . .", ". . . . ."],
        marks,
        walls=[(4, 1, "west"), (4, 2, "north")],
        extra_designs={f"t{n}": DESIGNS["h"] for n in range(5)},
    )
    return {**document, "finished": True}


def test_a_stretch_on_show_takes_the_entries_and_the_run_stays(page, judged):
    judged.map = RescueMapFactory(stage=judged.stage, definition=_zone_last())
    judged.run.map = judged.map
    judged.run.save(update_fields=["map"])
    judged.started(FRESH)
    open_page(page, judged, "scoring")
    stretch = lambda name: page.get_by_role("button", name=re.compile(name))  # noqa: E731
    heading = page.locator(".rj-gh")
    one_more = page.locator(".rj-tile-card .rj-stepper").first.get_by_role(
        "button", name="One more"
    )
    page.get_by_role("button", name="Yes, reached").click()
    expect(stretch("^Stretch 2.*current")).to_be_visible()

    stretch("^Stretch 1").click()
    expect(heading.filter(has_text="Stretch 1 of 3")).to_be_visible()
    one_more.click()
    page.get_by_role("button", name="No, not reached").click()
    expect(stretch("^Stretch 1, checkpoint not reached")).to_be_visible()
    expect(stretch("^Stretch 2.*current")).to_be_visible()

    stretch("^Stretch 3").click()
    expect(heading.filter(has_text="Evaczone 3 of 3")).to_be_visible()
    one_more.click()
    expect(page.locator(".rj-sync")).to_have_class(re.compile("ok"))
    log = saved(judged.refresh())
    assert log["controls"]["reached"] == {"cp:1": False}
    stretches = {
        row: v
        for rows in log["inputs"].values()
        if isinstance(rows, dict)
        for row, v in rows.items()
    }
    assert (stretches["cp:1"]["lop"], stretches["last"]["lop"]) == (1, 1)
    assert "cp:2" not in stretches

    # both LoP blocks fill the zone stretch's entry: Review lists it once, under the block that shows there
    open_page(page, judged, "review")
    expect(page.get_by_text("LoP Evac · stretch 3")).to_have_count(1)
    expect(page.get_by_text("LoP Normal · stretch 3")).to_have_count(0)
    expect(page.get_by_text("LoP Normal · stretch 1")).to_have_count(1)
