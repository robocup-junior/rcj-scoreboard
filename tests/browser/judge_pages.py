"""What the judge pages' browser tests share: the fixture's starting log, opening a page, the score, a
map tile by its name and the Maze world."""

import json
import re

from django.conf import settings
from django.test import Client
from playwright.sync_api import expect

from core.models import TournamentMembership
from rescue.constants import RESCUE_STAGE_TYPE_MAZE
from rescue.elements.schema import validate_type
from rescue.maps import format as map_format
from rescue.models import RescueElementType, RescueRun, RunPerson
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.judge_views_helpers import judge_url
from rescue.tests.line_map_helpers import DESIGNS, line_doc
from rescue.tests.maze_map_editor_helpers import maze_document
from rescue.tests.rules_helpers import stage_url
from rescue.tests.views_helpers import _map_with_two_checkpoints, _member, _run_stage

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


def laid_out(page):
    """The fonts are loaded and the screen has been scaled to the window (two frames after the last resize)."""
    page.evaluate(
        "document.fonts.ready.then(() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r))))"
    )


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


def new_run(world, log=FRESH):
    """Another run of the same team, map and judge (the tablet keeps its copy per run, so nothing carries
    over), advanced with ``log`` as its draft; ``log=None`` leaves it Not started."""
    world.run = RescueRunFactory(
        stage=world.stage, map=world.map, team=world.team, status=RescueRun.Status.PENDING
    )
    RunPerson.objects.create(run=world.run, user=world.judge, role="rescue.judge")
    if log:
        world.started(log)


BUNDLE = re.compile(r'(<script id="judge-bundle" type="application/json">)(.*?)(</script>)', re.S)


def with_flows(page, change):
    """Every scoring or review page the browser loads gets ``change(bundle)`` applied to its bundle first
    (the page's own code, taps, log and reload run as they do for a real bundle)."""

    def handler(route):
        response = route.fetch()
        body = response.text()
        found = BUNDLE.search(body)
        bundle = json.loads(found.group(2))
        change(bundle)
        text = (
            json.dumps(bundle)
            .replace("<", "\\u003c")
            .replace(">", "\\u003e")
            .replace("&", "\\u0026")
        )
        route.fulfill(response=response, body=body[: found.start(2)] + text + body[found.end(2) :])

    page.route(re.compile(r".*/judge/(scoring|review)/$"), handler)


def block(bundle, block_id):
    return next(b for b in bundle["screen"]["blocks"] if b["id"] == block_id)


def add_act(bundle, flow, after, **act):
    """An act node in ``flow`` wired from the node ``after``."""
    nodes = bundle["screen"]["flows"][flow]
    node_id = f"x{len(nodes['nodes']) + 1}"
    nodes["nodes"].append({"id": node_id, "type": "act", "x": 0, "y": 0, **act})
    nodes["links"].append({"from": after, "to": node_id})
    return node_id


def no_advance(bundle):
    """The Line template moves on after Yes and after No; a test that wants the judge to stay on the stretch
    takes the advance actions out."""
    for flow in bundle["screen"]["flows"].values():
        gone = {n["id"] for n in flow["nodes"] if n["type"] == "act" and n["do"] == "advance"}
        flow["nodes"] = [n for n in flow["nodes"] if n["id"] not in gone]
        flow["links"] = [x for x in flow["links"] if x["to"] not in gone]


def open_designer(context, live_server, page, archived=False, second_map=False, flag=False):
    """A host in the judge screen designer of a Line stage with a map of three stretches (``second_map``:
    two maps, a speed bump on the first; ``flag``: a Flag on the map, an element type that feeds no rule
    input), on the Scoring page with the preview drawn."""
    stage = _run_stage()
    if archived:
        stage.league.tournament.is_archived = True
        stage.league.tournament.save()
    first = _map_with_two_checkpoints()
    if second_map:  # a speed bump on it, so the preview has a scoring element to draw
        first = line_doc(
            ["t0* t1 t2 t3 t4", ". . . . .", ". . . . ."],
            {
                (1, 0): {"checkpoint": True},
                (3, 0): {"speedbump": True},
                (4, 0): {"checkpoint": True},
            },
            extra_designs={f"t{n}": DESIGNS["h"] for n in range(5)},
        )
        first = {**first, "name": "CMS Final", "finished": True}
    if flag:
        spec = validate_type({"id": "flag", "name": "Flag", "placement": "icon", "league": "line"})
        row = RescueElementType(stage=stage, league="line")
        row.set_document(spec)
        row.save()
        placed = {"id": "flag@1,0,0#0", "type": "flag", "tile": [1, 0, 0], "attrs": {}}
        first = map_format.read(
            {**first, "types": [*first["types"], spec], "elements": [*first["elements"], placed]}
        )
    RescueMapFactory(stage=stage, definition=first)
    if second_map:  # one checkpoint fewer: two stretches instead of three
        short = line_doc(
            ["t0* t1 t2 t3 t4", ". . . . ."],
            {(2, 0): {"checkpoint": True}},
            extra_designs={f"t{n}": DESIGNS["h"] for n in range(5)},
        )
        RescueMapFactory(
            stage=stage, name="Short", definition={**short, "name": "Short", "finished": True}
        )
    client = Client()
    client.force_login(_member(stage.league.tournament, TournamentMembership.Role.HOST))
    cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
    context.add_cookies(
        [{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "url": live_server.url}]
    )
    page.goto(stage_url("rescue:stage_judge_screen", stage))
    expect(page.locator("#jd-preview .rj-tile").first).to_be_visible()
    return page
