"""The Line builder on the server side: the tile set (what the palette offers, which attributes the
rule set can link), the embedded designs, the checks of a map document, the cards and environment the
editor page hands the browser, the form's path summary and the PNG of a drawn design. Placing is
tested in ``test_line_placement.py``, the document's own rules in ``test_map_format.py``."""

import io
import json
import re

import pytest
from django.urls import reverse
from PIL import Image

from core.models import TournamentMembership
from core.tests.factories import TournamentFactory
from rescue import map_render
from rescue.maps import format as map_format
from rescue.maps import line_placement, line_route
from rescue.maps import model as map_model
from rescue.maps.checks import check_line
from rescue.maps.tile_library import palette, sets, stage_tiles
from rescue.models import RescueMap, RescueTileDesign
from rescue.tests.factories import RescueMapFactory
from rescue.tests.line_map_helpers import (
    ZONE_MARKS,
    ZONE_ROWS,
    ZONE_WALLS,
    design,
    drawn,
    library_designs,
    line_doc,
    without_input,
)
from rescue.tests.views_helpers import _map_editor_url, _member, _run_stage
from tests.world import module_world

pytestmark = pytest.mark.django_db

DRAWN = {
    "size_mm": 300,
    "strokes": [
        {"kind": "line", "colour": "#000000", "width": 15, "points": [[0, 150], [300, 150]]},
        {"kind": "marker", "colour": "#00a551", "points": [[40, 120]], "angle": 0},
    ],
}


def build_world():
    """A tournament with a Line stage and a host."""
    tournament = TournamentFactory(is_public=False)
    return tournament, _run_stage(tournament), _member(tournament, TournamentMembership.Role.HOST)


world = module_world(build_world)


@pytest.fixture
def tournament(world):
    return world[0]


@pytest.fixture
def stage(world):
    return world[1]


@pytest.fixture
def host_client(client, world):
    client.force_login(world[2])
    return client


def line_map(tournament, doc=None, *, stage, **map_fields):
    map_ = RescueMapFactory(stage=stage, definition=doc or line_doc(["h* h"]), **map_fields)
    return stage, map_, _map_editor_url(tournament, stage.league, stage, map_)


def line_page(client, tournament, doc=None, *, stage, **map_fields):
    stage, map_, url = line_map(tournament, doc, stage=stage, **map_fields)
    return stage, map_, url, client.get(url)


# --- the tile set -------------------------------------------------------------------------------


@pytest.mark.sweep
def test_a_library_design_becomes_a_palette_design_with_the_documents_sides():
    design = RescueTileDesign.objects.create(
        name="Corner",
        kind=RescueTileDesign.Kind.DRAWING,
        shapes=drawn({"west": "south", "south": "west"}),
    )
    shown = palette.entry(design)
    assert shown["edges"] == [{"side": "south", "at": 150}, {"side": "west", "at": 150}]
    assert shown["paths"] == {"west": "south", "south": "west"}


@pytest.mark.sweep
def test_a_drawn_design_brings_its_picture_and_the_paths_worked_out_from_its_strokes():
    design = RescueTileDesign.objects.create(
        name="Drawn",
        kind=RescueTileDesign.Kind.DRAWING,
        shapes=DRAWN["strokes"],
        links=[{"input": "in_gap", "count": 1}],
    )
    shown = palette.entry(design)
    assert shown["svg"].startswith("<svg")
    assert shown["paths"] == {"east": "west", "west": "east"}  # connections.design_paths
    assert shown["links"] == [{"input": "in_gap", "count": 1}]


def test_a_placed_drawn_design_is_embedded_with_its_strokes_and_paths_and_the_file_reads_back():
    design = RescueTileDesign.objects.create(
        name="Drawn", kind=RescueTileDesign.Kind.DRAWING, shapes=DRAWN["strokes"]
    )
    shown = palette.entry(design)
    doc = map_format.read(
        {
            "format": "rcj-rescue-map",
            "version": 2,
            "league": "line",
            "size": {"width": 2, "length": 1},
        }
    )
    line_placement.place_tile(doc, {shown["id"]: shown}, shown["id"], [0, 0, 0])
    line_placement.place_tile(doc, {shown["id"]: shown}, shown["id"], [1, 0, 0])
    doc["start"] = {"x": 0, "y": 0, "z": 0}
    read = map_format.read(json.loads(json.dumps(doc)))
    embedded = read["tile_set"]["designs"][shown["id"]]
    assert (embedded["paths"], embedded["shapes"]) == (shown["paths"], DRAWN["strokes"])
    assert [(p["tile"][0], p["enter"], p["exit"]) for p in read["route"]["passages"]] == [
        (0, "west", "east"),
        (1, "west", "east"),
    ]


@pytest.mark.sweep
def test_the_palette_offers_the_stages_own_tiles_and_its_filter_starts_on_their_label(
    host_client, tournament, stage
):
    mine = library_designs(stage)
    elsewhere = RescueTileDesign.objects.create(
        name="Library only",
        kind=RescueTileDesign.Kind.DRAWING,
        shapes=DRAWN["strokes"],
        labels=["Other"],
    )
    resp = line_page(host_client, tournament, stage=stage)[3]
    env = resp.context["builder_environment"]
    offered = {d["name"] for d in env["palette"].values()}
    assert {d.name for d in mine.values()} <= offered and elsewhere.name not in offered
    label = stage_tiles.stage_label(stage)
    assert label and env["tileLabels"] == resp.context["tile_labels"] == [label]
    assert resp.context["tile_label_choices"] == [(label, label)]
    own = {d.name for d in mine.values()}
    assert all(d["labels"] == [label] for d in env["palette"].values() if d["name"] in own)
    assert ("Line common", "Line common") in resp.context["palette_group_choices"]


@pytest.mark.sweep
def test_a_map_embedding_a_library_tile_finds_the_stages_copy_under_the_same_id(
    host_client, tournament, stage
):
    site = RescueTileDesign.objects.create(
        name="Corner",
        kind=RescueTileDesign.Kind.DRAWING,
        shapes=drawn({"west": "south", "south": "west"}),
        labels=["L"],
    )
    stage_tiles.load(stage, "L")
    copy = RescueTileDesign.objects.get(stage=stage)
    assert copy.source == site and palette.key_of(copy) == palette.key_of(site) == f"lib-{site.pk}"
    doc = line_doc(["h* h"], extra_designs={palette.key_of(site): {"name": "Corner"}})
    env = line_page(host_client, tournament, doc, stage=stage)[3].context["builder_environment"]
    assert [d["name"] for d in env["palette"].values()].count("Corner") == 1
    key = palette.key_of(site)
    copy.source = None  # what deleting the library tile does to the copy
    copy.save()
    assert palette.key_of(copy) == key  # the id the maps embed stays
    env = line_page(host_client, tournament, doc, stage=stage)[3].context["builder_environment"]
    assert [d["name"] for d in env["palette"].values()].count("Corner") == 1


@pytest.mark.sweep
def test_the_label_filter_lists_the_stages_label_when_none_of_its_tiles_carry_it(
    host_client, tournament, stage
):
    label = stage_tiles.stage_label(stage)
    stage_tiles.rows(stage).update(labels=["Other"])
    resp = line_page(host_client, tournament, stage=stage)[3]
    assert resp.context["tile_labels"] == [label]
    assert (label, label) in resp.context["tile_label_choices"]


def test_a_design_the_map_carries_that_the_library_lacks_is_still_offered(
    host_client, tournament, stage
):
    doc = line_doc(["h* h"])
    env = line_page(host_client, tournament, doc, stage=stage)[3].context["builder_environment"]
    carried = env["palette"]["h"]
    assert (carried["labels"], carried["paths"]) == ([], {"east": "west", "west": "east"})
    assert carried["routes"]  # the ways through the tile, which the browser walks


def test_a_rule_set_without_a_gap_input_makes_the_gap_link_none_and_the_tile_asks_to_be_relinked(
    host_client, tournament, stage
):
    library_designs(stage)
    notes = lambda: line_page(host_client, tournament, stage=stage)[3].context[  # noqa: E731
        "builder_environment"
    ]["notes"]
    assert notes() == {}
    gap = RescueTileDesign.objects.get(name="Gap tile")
    without_input(stage, "in_gap")
    gap.refresh_from_db()
    assert (gap.links, gap.lost_links) == ([], [{"input": "in_gap", "count": 1}])
    assert notes() == {
        palette.key_of(gap): ["Gap tile: no link to Gap any more; relink it on the Tile set tab"]
    }
    # the public builder has no rule set to check against: no note
    assert palette.notes_for([palette.entry(gap)], None) == {}
    assert sets.link_attrs({"links": [{"input": "in_gap", "count": 1}]}, None).kept


def test_the_checks_name_the_tiles_of_a_design_with_an_attribute_the_rules_lack(
    host_client, tournament, stage
):
    without_input(stage, "in_gap")
    doc = line_doc(
        ["h* gapped"],
        extra_designs={
            "gapped": design(
                {"west": "east", "east": "west"}, links=[{"input": "in_gap", "count": 1}]
            )
        },
    )
    resp = line_page(host_client, tournament, doc, stage=stage)[3]
    found = {p.code: p for p in resp.context["cards"]["problems"]}["design-unavailable"]
    assert (found.level, found.tiles) == ("todo", ("1,0,0",))
    assert "Gap not available with the current rule set" in found.message


# --- the checks ---------------------------------------------------------------------------------


def codes(doc, layout=None, graph=None):
    return {p.code: p for p in check_line(doc, layout, graph)}


@pytest.mark.sweep
def test_no_start_tile_is_a_to_do_and_a_route_that_goes_nowhere_a_must_fix():
    assert codes(line_doc(["h h"]))["no-start"].level == "todo"
    found = codes(line_doc(["h* h"]))
    assert found["route-no-end"].level == "must"
    assert found["route-no-end"].tiles == ("1,0,0",)


@pytest.mark.sweep
def test_a_course_from_the_start_through_the_zone_to_the_end_tile_has_no_route_problem():
    doc = line_doc(ZONE_ROWS, ZONE_MARKS, walls=ZONE_WALLS)
    assert not {c for c in codes(doc) if c.startswith("route")}


@pytest.mark.sweep
def test_the_form_works_out_the_path_from_the_route(host_client, tournament, stage):
    doc = line_doc(ZONE_ROWS, {(0, 0): {"checkpoint": True}, **ZONE_MARKS}, walls=ZONE_WALLS)
    _stage, map_, url = line_map(tournament, doc, stage=stage)
    sent = {**doc, "path": {"count": 99, "evacuation_lop_index": 9}}
    resp = host_client.post(
        url,
        {
            "action": "save",
            "name": "Final",
            "live_victims": 3,
            "dead_victims": 2,
            "league_type": "standard",
            "definition_json": json.dumps(sent),
        },
    )
    assert resp.status_code == 302
    map_.refresh_from_db()
    saved = map_.definition
    assert saved["path"] == {"count": 4, "evacuation_lop_index": 1}
    assert saved["victims"] == {"live": 3, "dead": 2}
    assert (map_.live_victims, map_.dead_victims) == (3, 2)
    assert saved["path"] == line_route.path_summary(saved["route"]["passages"])


# --- the page -----------------------------------------------------------------------------------


@pytest.mark.sweep
def test_only_a_site_admin_is_offered_the_link_to_edit_tiles(
    host_client, admin_user, tournament, stage
):
    url = line_page(host_client, tournament, stage=stage)[2]
    assert host_client.get(url).context["tiles_url"] == ""
    host_client.force_login(admin_user)
    assert host_client.get(url).context["tiles_url"] == reverse("rescue_tiles:library")


def test_the_preview_adds_the_maximum_score_of_a_course_that_reaches_the_exit(
    host_client, tournament, stage
):
    _stage, _map, url = line_map(tournament, stage=stage)
    on_screen = line_doc(ZONE_ROWS, {(0, 0): {"obstacle": 1}, **ZONE_MARKS}, walls=ZONE_WALLS)
    html = host_client.post(
        url, {"action": "elements_preview", "definition_json": json.dumps(on_screen)}
    ).content.decode()
    assert re.search(r"Maximum score with .*: <strong>[1-9]\d*</strong>", html)


def test_a_map_with_judged_runs_is_locked_and_can_be_duplicated(host_client, tournament, stage):
    from rescue.models import RescueRun
    from rescue.tests.factories import RescueRunFactory

    stage, map_, url, _resp = line_page(host_client, tournament, stage=stage, name="Played")
    RescueRunFactory(stage=stage, map=map_, status=RescueRun.Status.SCORED)
    assert host_client.get(url).context["locked"] is True
    assert host_client.post(url, {"action": "duplicate", "name": "Changed"}).status_code == 302
    copy_ = RescueMap.objects.exclude(pk=map_.pk).get(stage=stage)
    assert (copy_.name, copy_.definition) == ("Played copy", map_.definition)


def test_the_page_posts_back_the_document_it_was_given_and_it_is_what_is_saved(
    host_client, tournament, stage
):
    _stage, map_, url, resp = line_page(
        host_client, tournament, line_doc(ZONE_ROWS, ZONE_MARKS, walls=ZONE_WALLS), stage=stage
    )
    shown = resp.context["map_document"]  # the page's copy, with the ways through each design
    assert all(d["routes"] for d in shown["tile_set"]["designs"].values() if d["paths"])
    sent = {**shown, "victims": {"live": 2, "dead": 1}}
    post = host_client.post(
        url,
        {
            "action": "save",
            "name": "Round trip",
            "live_victims": 2,
            "dead_victims": 1,
            "league_type": "standard",
            "definition_json": json.dumps(sent),
        },
    )
    assert post.status_code == 302
    map_.refresh_from_db()
    expected = map_format.read({**sent, "name": "Round trip"})
    expected["path"] = line_route.path_summary(expected["route"]["passages"])
    assert map_.definition == map_format.read(expected)
    assert "routes" not in next(iter(map_.definition["tile_set"]["designs"].values()))


# --- the PNG ------------------------------------------------------------------------------------


def test_the_png_draws_a_drawn_design_the_tinted_zone_and_its_walls(stage):
    doc = line_doc(
        ["drawn* . ."],
        {(0, 0): {"zone_entrance": "east"}},
        extra_designs={
            "drawn": {"shapes": DRAWN["strokes"]},
        },
    )
    doc = map_format.read({**doc, "walls": [{"x": 2, "y": 0, "z": 0, "side": "west"}]})
    assert doc["route"]["end"] == "zone"
    map_ = RescueMapFactory(stage=stage, definition=doc, width=3, length=1)
    image = map_render.render_line_map_png(map_model.load(map_))
    assert image.size == (192, 64)
    assert image.getpixel((32, 32)) == (0, 0, 0)  # the black line through the middle of the tile
    assert image.getpixel((32, 8)) == (255, 255, 255)  # white either side of it
    marker = image.getpixel((11, 26))  # the green marker, a little blurred by the scaling
    assert all(abs(got - want) <= 12 for got, want in zip(marker, (0, 165, 81), strict=True))
    assert image.getpixel((128, 40)) == map_render._LINE_WALL_COLOR  # the wall behind the zone cell
    assert image.getpixel((100, 55)) == map_render._LINE_ZONE_FILL  # the zone cell has no tile
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    assert Image.open(buffer).size == (192, 64)


def test_the_png_draws_the_colours_and_areas_of_a_drawn_design(stage):
    shapes = [
        {"kind": "area", "colour": "#d62828", "width": 0, "points": [[0, 0], [150, 0], [150, 150]]},
        {"kind": "line", "colour": "#9ca3af", "width": 30, "points": [[0, 250], [300, 250]]},
    ]
    doc = line_doc(["drawn*"], extra_designs={"drawn": {"shapes": shapes}})
    map_ = RescueMapFactory(stage=stage, definition=doc, width=1, length=1)
    image = map_render.render_line_map_png(map_model.load(map_))
    assert image.size == (64, 64)
    red = image.getpixel((23, 15))  # inside the filled triangle
    assert red[0] > 190 and red[1] < 70
    silver = image.getpixel((32, 51))  # the grey line, not black
    assert all(abs(got - want) <= 12 for got, want in zip(silver, (156, 163, 175), strict=True))
    assert image.getpixel((55, 8)) == (255, 255, 255)  # white where nothing is drawn


def test_the_png_button_downloads_one_floor_of_the_saved_map(host_client, tournament, stage):
    stage, map_, _url = line_map(tournament, line_doc(["h* h"]), stage=stage)
    png = reverse(
        "rescue:stage_map_png",
        kwargs={
            "slug": tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "map_pk": map_.pk,
        },
    )
    resp = host_client.get(png)
    assert (resp.status_code, resp["Content-Type"]) == (200, "image/png")
    assert Image.open(io.BytesIO(resp.content)).size == (128, 64)
    assert host_client.get(png, {"floor": 3}).status_code == 404
    sharp = host_client.get(png, {"detail": 2})  # what the judge screen designer draws
    assert Image.open(io.BytesIO(sharp.content)).size == (256, 128)
    assert host_client.get(png, {"detail": 2}, HTTP_IF_NONE_MATCH=sharp["ETag"]).status_code == 304
    assert host_client.get(png, HTTP_IF_NONE_MATCH=sharp["ETag"]).status_code == 200  # another size
