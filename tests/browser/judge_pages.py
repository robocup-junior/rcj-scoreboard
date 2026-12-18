"""What the judge pages' browser tests share: the fixture's starting log, opening a page, the score, a
map tile by its name and the Maze world."""

import re

from playwright.sync_api import expect

from rescue.constants import RESCUE_STAGE_TYPE_MAZE
from rescue.models import RunPerson
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.judge_views_helpers import judge_url
from rescue.tests.maze_map_editor_helpers import maze_document
from rescue.tests.views_helpers import _run_stage

#: What the judge has entered when a test starts: the checks done, the clock not started.
FRESH = {
    "v": 2,
    "start": {"checks": {"name": "ok", "team": "ok", "robot": "ok"}},
    "clock": {},
    "inputs": {},
    "controls": {},
    "events": [],
}


def open_page(page, world, name):
    page.goto(judge_url(name, world.stage, world.run))
    expect(page.locator("#judge-app .rj")).to_be_visible()


def score(page):
    return page.locator("[data-score]").first


def settled(page):
    """The server's number, once it has answered (not "…" or the dash)."""
    expect(score(page)).to_have_text(re.compile(r"^-?\d+$"))
    return score(page).inner_text()


def tile(page, name):
    """The map tile whose elements are called ``name`` (the tap target over the picture)."""
    return page.locator(f'[data-a="tile"][aria-label^="{name}"]')


def maze_world(world):
    """The run becomes a Maze run: a blue tile and, on another tile, a victim on its north wall."""
    stage = _run_stage(
        world.tournament, stage_type=RESCUE_STAGE_TYPE_MAZE, league=world.stage.league
    )
    world.stage = stage
    world.map = RescueMapFactory(
        stage=stage,
        definition=maze_document(
            size=(3, 1, 1), placed=[("blue", 1, 0, 0), ("phi", 2, 0, 0, "north")]
        ),
    )
    world.run = RescueRunFactory(stage=stage, map=world.map, team=world.team)
    RunPerson.objects.create(run=world.run, user=world.judge, role="rescue.judge")
