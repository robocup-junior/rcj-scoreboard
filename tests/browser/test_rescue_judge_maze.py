"""The Maze judge screen builds its rows from the map's element type names, which are free text."""

from playwright.sync_api import expect

from rescue.models import RescueRun
from rescue.tests.factories import RescueMazeMapFactory, RescueRunFactory
from rescue.tests.maze_map_editor_helpers import _maze_stage, maze_document
from rescue.tests.views_helpers import _judge_url

NAME = '<img src=x onerror="window.__xss=1">'


def test_a_type_named_with_markup_is_shown_as_text_and_runs_nothing(host_page, smoke):
    stage = _maze_stage(smoke.tournament)
    document = maze_document(placed=[("phi", 0, 0, 0, "north")])
    for t in document["types"]:
        if t["id"] == "phi":
            t["name"] = NAME
    map_ = RescueMazeMapFactory(stage=stage, definition=document)
    run = RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.PENDING)

    host_page.goto(_judge_url(stage, run))
    row = host_page.locator("[data-tiles-body] tr", has_text="rescued")
    expect(row.first).to_contain_text(NAME)
    assert row.first.locator("img").count() == 0
    assert host_page.evaluate("window.__xss") is None


def test_a_log_saved_with_markup_in_its_counts_is_drawn_as_numbers_and_runs_nothing(
    host_page, smoke
):
    """A log is judge input that is stored and drawn again for the next viewer: the counts in it are
    read as numbers, whatever the log holds (the server now refuses such a log, but an old row may
    carry one)."""
    stage = _maze_stage(smoke.tournament)
    document = maze_document(placed=[("phi", 0, 0, 0, "north"), ("blue", 1, 0, 0)])
    map_ = RescueMazeMapFactory(stage=stage, definition=document)
    bad = '"><img src=x onerror="window.__xss=1">'
    log = {
        "tiles": {
            "1,1,0": {"rescue_kits": {"top": bad}, "scored_victims": {"top": bad}},
            "3,1,0": {"blue_visits": bad},
        },
        "LoPs": bad,
        "misidentification": bad,
    }
    run = RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.PENDING, judge_log=log)

    host_page.goto(_judge_url(stage, run))
    expect(host_page.locator("[data-blue-visits]")).to_have_value("0")
    expect(host_page.locator("[data-victim-kits]").first).to_have_value("0")
    expect(host_page.locator("[data-lops-input]")).to_have_value("0")
    assert host_page.locator("[data-tiles-body] img").count() == 0
    assert host_page.evaluate("window.__xss") is None
