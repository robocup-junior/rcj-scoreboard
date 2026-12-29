"""The Maze builder on the server side: the checks of a map document, the cards and palette the
editor page hands the browser, the preview, and the cognitive-target PDF. Placing is tested in
``test_maze_placement.py``, the document's own rules in ``test_map_format.py``."""

import json
import re

import pytest
from django.urls import reverse

from rescue.elements.seeds import seed_types
from rescue.maps import model as map_model
from rescue.maps import targets_pdf
from rescue.maps.checks import check_maze
from rescue.maps.taps import judge_taps
from rescue.rules import library
from rescue.rules.layout.starter import starter
from rescue.rules.models import RescueStageRules
from rescue.rules.service import rule_set_for
from rescue.tests.factories import RescueMazeMapFactory
from rescue.tests.maze_map_editor_helpers import _maze_stage, maze_document
from rescue.tests.views_helpers import _map_editor_url
from rescue.views import map_elements

pytestmark = pytest.mark.django_db

MAZE_GRAPH = next(
    e["definition"]
    for e in json.loads(library.BUNDLED.read_text(encoding="utf-8"))["rule_sets"]
    if e["name"] == "Rescue Maze 2027"
)
HARMED, STABLE, FAKE = list("BYYYY"), list("GYYYY"), list("BBYYY")


def problems(document, layout=None, graph=None):
    return {p.code: p for p in check_maze(document, layout, graph)}


# --- the checks --------------------------------------------------------------------------------


def test_a_second_start_tile_is_a_must_fix_naming_both():
    document = maze_document(placed=[("start", 2, 0, 0)])
    found = problems(document)["many-starts"]
    assert (found.level, found.tile, found.tiles) == ("must", "2,0,0", ("0,0,0", "2,0,0"))
    assert "no-start" not in problems(document)
    assert "many-starts" not in problems(maze_document())


@pytest.mark.parametrize(
    ("document", "tiles"),
    [
        (maze_document(placed=[("black", 1, 0, 0), ("phi", 1, 0, 0, "north")]), ("1,0,0",)),
        (
            maze_document(size=(3, 1, 2), tiles=[(1, 0, 0, 1)], placed=[("phi", 1, 0, 0, "north")]),
            ("1,0,0",),
        ),
        (
            maze_document(
                walls=[(2, 0, 0, "west")], placed=[("blue", 2, 0, 0), ("phi", 1, 0, 0, "east")]
            ),
            ("1,0,0", "2,0,0"),
        ),
    ],
    ids=["own black tile", "own floor change", "blue tile across the edge"],
)
def test_a_victim_on_or_next_to_a_forbidden_tile_names_both_tiles(document, tiles):
    found = problems(document)["victim-forbidden"]
    assert (found.level, found.tile, found.tiles) == ("must", "1,0,0", tiles)


@pytest.mark.parametrize(
    ("walls", "edge", "hangs"),
    [
        ([], "south", False),  # a free edge between two tiles
        ([(0, 1, 0, "north")], "south", True),  # the wall is the neighbour's north edge
        ([], "north", True),  # the border is a wall
    ],
    ids=["no wall", "wall named by the neighbour", "border"],
)
def test_a_victim_needs_a_wall_to_hang_on(walls, edge, hangs):
    document = maze_document(size=(1, 2, 1), walls=walls, placed=[("phi", 0, 0, 0, edge)])
    assert ("victim-no-wall" in problems(document)) is not hangs


@pytest.mark.parametrize(
    ("attrs", "expected"),
    [
        ({"rings": HARMED, "state": "stable"}, "its rings make it harmed"),
        ({"state": "harmed"}, "no full pattern"),
        ({"rings": HARMED, "state": "harmed"}, None),
        ({"rings": FAKE, "state": "fake"}, None),
        ({"rings": FAKE}, "make no state"),  # a deliberate fake says so
    ],
    ids=["state disagrees", "no rings", "agrees", "fake agrees", "fake not said"],
)
def test_a_cognitive_target_says_what_its_rings_make_it(attrs, expected):
    document = maze_document(placed=[("cognitive", 1, 0, 0, "north", attrs)])
    found = problems(document).get("cognitive-rings")
    assert (found is None) if expected is None else expected in found.message


@pytest.mark.parametrize(
    ("league_type", "placed", "refused"),
    [
        ("entry", ("ramp", 1, 0, 0), True),
        ("entry", ("phi", 1, 0, 0, "north"), True),
        ("entry", ("checkpoint", 1, 0, 0), False),
        ("standard", ("ramp", 1, 0, 0), False),
    ],
)
def test_entry_refuses_elevated_terrain_and_victims(league_type, placed, refused):
    document = maze_document(league_type=league_type, placed=[placed])
    assert ("entry-refused" in problems(document)) is refused


def test_a_placed_type_linked_to_an_input_the_rules_do_not_have_is_a_note():
    layout = starter(MAZE_GRAPH)
    mystery = {
        "id": "mystery",
        "name": "Mystery",
        "placement": "icon",
        "link": {"input": "in_gone"},
    }
    document = maze_document(
        placed=[("mystery", 1, 0, 0)], types=[*seed_types("maze").values(), mystery]
    )
    found = {p.code: p for p in check_maze(document, layout, MAZE_GRAPH)}["input-removed"]
    assert (found.level, found.element, found.tiles) == ("note", "mystery@1,0,0#0", ())
    assert found.tile == "1,0,0"
    assert "input-removed" not in {p.code for p in check_maze(document, None, None)}


# --- what the judge taps ----------------------------------------------------------------------


def test_placed_checkpoints_are_counted_and_an_unscorable_victim_shows_no_points():
    document = maze_document(placed=[("checkpoint", 0, 0, 0), ("phi", 1, 0, 0, "north")])
    layout = starter(MAZE_GRAPH)
    assert {t["id"]: t["count"] for t in judge_taps(document, layout, MAZE_GRAPH, "maze")["types"]}[
        "in_checkpoint"
    ] == 1
    without_victims = {
        **MAZE_GRAPH,
        "nodes": [n for n in MAZE_GRAPH["nodes"] if n["id"] != "in_victims"],
    }
    unsure = judge_taps(document, layout, without_victims, "maze")
    assert [r["points"] for r in unsure["victims"]] == [None]


# --- the editor page: palette, cards, preview --------------------------------------------------


def maze_page(client, tournament, map_=None, stage=None):
    stage = stage or _maze_stage(tournament)
    map_ = map_ or RescueMazeMapFactory(stage=stage, definition=maze_document())
    url = _map_editor_url(tournament, stage.league, stage, map_)
    return stage, map_, url, client.get(url)


def test_without_a_rule_set_no_input_is_known_and_every_type_is_still_offered(
    host_client, tournament
):
    stage = _maze_stage(tournament)
    RescueStageRules.objects.filter(stage=stage).delete()
    resp = maze_page(host_client, tournament, stage=stage)[3]
    env = resp.context["builder_environment"]
    assert (env["ruleSet"], env["ruleSetName"], env["inputs"], env["ruleInputs"]) == (
        False,
        "",
        {},
        None,
    )
    assert {t["id"] for t in env["types"]} == set(seed_types("maze"))


def test_the_preview_refuses_a_document_off_the_map_with_the_format_sentence(
    host_client, tournament
):
    _stage, _map, url, _resp = maze_page(host_client, tournament)
    on_screen = {**maze_document(), "elements": [{"id": "a", "type": "phi", "tile": [9, 0, 0]}]}
    resp = host_client.post(
        url, {"action": "elements_preview", "definition_json": json.dumps(on_screen)}
    )
    assert resp.status_code == 400
    assert "x must be a whole number from 0 to 2" in resp.content.decode()


def test_the_maximum_and_the_route_problems_join_the_cards_when_they_exist(
    host_client, tournament, monkeypatch
):
    from rescue.maps.checks import MapProblem

    class Gone(Exception):
        pass

    calls = []

    def maximum(rule_set, document):
        calls.append(rule_set.name)
        return {"score": 120, "breakdown": [{"node": "v", "label": "Victims", "value": 100}]}

    monkeypatch.setattr(map_elements, "maximum_score", maximum)
    monkeypatch.setattr(map_elements, "MaximumScoreError", Gone)
    monkeypatch.setattr(
        map_elements,
        "maze_path_problems",
        lambda *a, **k: [MapProblem("note", "far", "Tile 2 is far.", "2,0,0", tiles=("2,0,0",))],
    )
    stage, _map, url, resp = maze_page(host_client, tournament)
    cards = resp.context["cards"]
    # no node ticked: the final score alone
    assert cards["maximum"] == {"score": 120, "rule_set": calls[0], "breakdown": []}
    assert "How it adds up" not in resp.content.decode()
    rule_set = rule_set_for(stage)
    node = next(n for n in rule_set.definition["nodes"] if n["type"] == "multiply")
    node["show_score"] = True
    rule_set.save()
    monkeypatch.setattr(
        map_elements,
        "maximum_score",
        lambda *a: {
            "score": 120,
            "breakdown": [{"node": node["id"], "label": "Victims", "value": 1}],
        },
    )
    resp = host_client.get(url)
    assert resp.context["cards"]["maximum"]["breakdown"][0]["label"] == "Victims"
    assert "How it adds up" in resp.content.decode()
    assert "far" in [p.code for p in cards["problems"]]
    monkeypatch.setattr(map_elements, "maximum_score", lambda *a: (_ for _ in ()).throw(Gone()))
    assert host_client.get(url).context["cards"]["maximum"] is None


# --- the cognitive-target PDF -----------------------------------------------------------------


def pdf_url(tournament, stage, map_):
    return reverse(
        "rescue:stage_map_targets_pdf",
        kwargs={
            "slug": tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "map_pk": map_.pk,
        },
    )


def streams(pdf: bytes) -> str:
    return b"\n".join(re.findall(rb"stream\n(.*?)\nendstream", pdf, re.S)).decode("latin-1")


def test_ten_targets_need_two_pages():
    one = {"rings": STABLE, "state": "Stable", "label": "t"}
    pdf = targets_pdf.render([one] * (targets_pdf.PER_PAGE + 1))
    assert len(re.findall(rb"/Type /Page\b", pdf)) == 2


def test_the_endpoint_prints_the_maps_cognitive_targets(host_client, tournament):
    stage = _maze_stage(tournament)
    document = maze_document(
        placed=[
            ("cognitive", 1, 0, 0, "north", {"rings": HARMED, "state": "harmed"}),
            ("cognitive", 2, 0, 0, "north", {"rings": FAKE, "state": "fake", "name": "Decoy"}),
        ]
    )
    map_ = RescueMazeMapFactory(stage=stage, name="Final", definition=document)
    resp = host_client.get(pdf_url(tournament, stage, map_))
    assert resp.status_code == 200 and resp["Content-Type"] == "application/pdf"
    assert "Final-cognitive-targets.pdf" in resp["Content-Disposition"]
    text = streams(resp.content)
    assert "(Harmed) Tj" in text and "(Fake) Tj" in text
    assert r"(Cognitive target @ \(2, 1\)) Tj" in text and "(Decoy) Tj" in text


def test_the_maze_png_draws_tile_fills_and_walls_from_the_document():
    from rescue import map_render

    doc = maze_document(size=(3, 1, 1), walls=[(1, 0, 0, "west")], placed=[("black", 2, 0, 0)])
    map_ = RescueMazeMapFactory(stage=_maze_stage(), definition=doc, width=3, length=1)
    image = map_render.render_maze_map_png(map_model.load(map_))
    assert image.size == (3 * 40 + 4 * 8, 40 + 2 * 8)
    assert image.getpixel((124, 28)) == (17, 24, 39)  # the black tile's own colour
    assert image.getpixel((20, 28)) == (14, 116, 144)  # the start tile's own colour
    assert image.getpixel((76, 28)) == map_render._MAZE_EMPTY_COLOR
    assert image.getpixel((52, 28)) == map_render._MAZE_WALL_COLOR  # the wall between tiles 0 and 1
    assert image.getpixel((4, 28)) == map_render._MAZE_WALL_COLOR  # the outer wall
