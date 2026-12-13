"""The Line tile library: shapes, the bundled tiles, which designs a rule set can use and what a
design's links become under it, and the site admin page's actions."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.contrib.staticfiles import finders
from django.core.exceptions import ValidationError
from django.urls import reverse

from rescue.maps.tile_library import connections, drawing, library, markers, palette, sets
from rescue.models import RescueTileDesign
from rescue.rules import library as rule_library

pytestmark = pytest.mark.django_db

LINE, ENTRY = "Rescue Line 2026", "Rescue Line Entry 2026"


def shape(kind="line", points=((10, 10), (100, 10)), width=15, colour="#000000"):
    return {"kind": kind, "colour": colour, "width": width, "points": [list(p) for p in points]}


ACROSS = shape(points=((0, 150), (300, 150)))


# --- the shapes ---------------------------------------------------------------------------------


def test_shapes_are_canonicalized_to_hundredths_and_whole_numbers_and_a_missing_colour_is_black():
    data = [{"kind": "polyline", "width": 12.5, "points": [(10.004, 20.0), (30.456, 40), (50, 60)]}]
    assert drawing.canonical_shapes(data) == [
        {
            "kind": "polyline",
            "colour": "#000000",
            "width": 12.5,
            "points": [[10, 20], [30.46, 40], [50, 60]],
        }
    ]


@pytest.mark.parametrize(
    "data, said",
    [
        ([shape("curve")], "pen, polyline, line, arc, area or marker"),
        ([shape(width=0)], "1 to 60 mm"),
        ([shape(width=61)], "1 to 60 mm"),
        ([shape(colour="red")], "the colour must be a hex colour"),
        ([shape(colour="#12345")], "the colour must be a hex colour"),
        ([shape(colour="#12345g")], "the colour must be a hex colour"),
        ([shape(points=[(0, 0), (301, 0)])], "outside the 300 mm tile"),
        ([shape(points=[(0, 0), (5, 5), (9, 9)])], "a line has 2 points"),
        ([shape(points=[(5, 5), (5, 5)])], "two different points"),
        ([shape("arc", [(0, 0), (50, 50), (100, 100)])], "not in a straight line"),
        ([shape("polyline", [(0, 0)])], "at least 2 points"),
        ([shape("area", [(0, 0), (9, 9)], width=0)], "at least 3 points"),
        ([shape(width="15")], "must be a number"),
        ([{"kind": "line", "width": 15, "points": [[1, 2, 3], [4, 5]]}], "pair of numbers"),
        ([{"kind": "marker", "points": [[1, 1], [2, 2]], "angle": 0}], "a marker has one point"),
        ([{"kind": "marker", "points": [[1, 1]], "angle": 45}], "0, 90, 180 or 270"),
        ([{"kind": "marker", "points": [[1, 1]], "angle": 0, "colour": "#000000"}], "is green"),
        ([{"kind": "marker", "points": [[1, 1]]}], "must be a number"),
        ("line", "list of at most"),
    ],
)
def test_bad_shapes_are_refused_with_a_sentence(data, said):
    with pytest.raises(drawing.DrawingError, match=said):
        drawing.canonical_shapes(data)


def test_any_hex_colour_is_kept_in_lowercase_and_only_white_is_not_a_track():
    custom, paint = shape(colour="#7C3AED"), shape(colour="#FFFFFF")
    assert [s["colour"] for s in drawing.canonical_shapes([custom, paint])] == [
        "#7c3aed",
        "#ffffff",
    ]
    assert drawing.is_track(drawing.canonical_shapes([custom])[0])
    assert not drawing.is_track(drawing.canonical_shapes([paint])[0])
    swatches = drawing.COLOURS
    assert {"black", "green", "silver", "red", "white"} <= set(swatches)
    assert all(drawing.canonical_shapes([shape(colour=c)]) for c in swatches.values())


def test_a_design_holds_at_most_sixteen_markers():
    marker = {"kind": "marker", "points": [[10, 10]], "angle": 0}
    with pytest.raises(drawing.DrawingError, match="markers"):
        drawing.canonical_shapes([marker] * (drawing.MAX_MARKERS + 1))


def test_an_area_may_have_no_outline_and_a_marker_is_green():
    (box, marker) = drawing.canonical_shapes(
        [
            {"kind": "area", "colour": "#d62828", "points": [[0, 0], [50, 0], [50, 50]]},
            {"kind": "marker", "points": [[10.123, 20]], "angle": 90.0},
        ]
    )
    assert box["width"] == 0 and marker == {
        "kind": "marker",
        "colour": "#00a551",
        "points": [[10.12, 20]],
        "angle": 90,
    }


@pytest.mark.parametrize(
    "points, path",
    [
        # a quarter turn clockwise on screen, a three quarter turn, and a quarter turn back
        ([(200, 150), (180, 190), (150, 200)], "M200 150A50 50 0 0 1 150 200"),
        ([(200, 150), (150, 200), (150, 100)], "M200 150A50 50 0 1 1 150 100"),
        ([(150, 200), (180, 190), (200, 150)], "M150 200A50 50 0 0 0 200 150"),
    ],
)
def test_an_arc_is_drawn_as_the_circle_arc_through_its_three_points(points, path):
    svg = drawing.to_svg(drawing.canonical_shapes([shape("arc", points)]))
    assert f'<path d="{path}" fill="none" stroke="#000000" stroke-width="15"/>' in svg


def test_shapes_are_drawn_in_their_colours_in_order_on_white():
    svg = drawing.to_svg(
        drawing.canonical_shapes(
            [
                {"kind": "area", "colour": "#d62828", "points": [[0, 0], [50, 0], [50, 50]]},
                shape(),
                shape("polyline", [(1, 2), (3, 4), (5, 6)], colour="#9ca3af"),
                {"kind": "marker", "points": [[40, 40]], "angle": 0},
            ]
        )
    )
    assert 'viewBox="0 0 300 300"' in svg and 'fill="#fff"' in svg
    assert 'd="M0 0L50 0L50 50Z" fill="#d62828"' in svg
    assert 'd="M10 10L100 10"' in svg and 'stroke="#9ca3af"' in svg
    assert svg.index("#d62828") < svg.index('d="M10 10') and 'fill="#00a551"' in svg


# --- the bundled tiles ------------------------------------------------------------------------


def test_loading_the_bundled_tiles_is_idempotent_and_tags_the_bundled_line_rule_sets():
    first = library.load_bundled()
    assert first == RescueTileDesign.objects.count() == len(library.bundled_names())
    assert library.load_bundled() == 0
    assert {r.name for r in rule_library.library_rows()} >= {LINE, ENTRY}
    kinds = set()
    for design in RescueTileDesign.objects.prefetch_related("rule_sets"):
        assert design.builtin and {r.name for r in design.rule_sets.all()} == {LINE, ENTRY}
        kinds.add(design.kind)
        if design.kind == "picture":
            assert finders.find(library.PICTURES + design.image), design.image
    assert kinds == {"picture", "drawing"}


def test_a_shipped_picture_keeps_its_paths_and_has_edge_points_at_its_side_middles():
    library.load_bundled()
    seesaw = RescueTileDesign.objects.get(name="seesaw")
    assert seesaw.kind == "picture" and seesaw.shapes == []
    assert seesaw.paths == {"right": "left", "left": "right"}
    assert seesaw.edges == [{"side": "east", "at": 150}, {"side": "west", "at": 150}]
    assert RescueTileDesign.objects.get(name="ev1").edges == []


def test_reloading_resets_a_shipped_tile_to_the_committees_shapes_and_links_but_keeps_its_tags():
    library.load_bundled()
    tile = RescueTileDesign.objects.get(name="tile-11")
    original = tile.shapes
    assert tile.kind == "drawing" and original
    tile.links = [{"input": "in_gap", "count": 9}]
    tile.shapes = [ACROSS]
    tile.save()
    tile.rule_sets.clear()
    assert library.load_bundled() == 1
    tile.refresh_from_db()
    assert tile.links == [{"input": "in_gap", "count": 2}] and not tile.rule_sets.exists()
    assert tile.shapes == original


@pytest.mark.parametrize(
    "name, links",
    [
        ("tile-11", [("in_gap", 2)]),
        ("tile-15", [("in_intersection", 1)]),
        ("tile-28", [("in_gap", 1), ("in_intersection", 2)]),
        ("seesaw", [("in_seesaw", 1)]),
        ("tile-0", []),
    ],
)
def test_a_seeded_tile_links_the_inputs_of_the_line_rule_sets(name, links):
    library.load_bundled()
    row = RescueTileDesign.objects.get(name=name)
    assert [(k["input"], k["count"]) for k in row.links] == links


BUNDLED_TILES = json.loads(library.BUNDLED.read_text(encoding="utf-8"))["tiles"]
CONVERTED = [e for e in BUNDLED_TILES if "shapes" in e]


def test_the_conversion_kept_most_pictures_and_left_the_rest_as_pictures():
    assert len(CONVERTED) >= 70
    assert {e["name"] for e in BUNDLED_TILES if "shapes" not in e} == {
        "seesaw",
        "ev1",
        "ev2",
        "ev3",
        "tile-58",
    }


PICTURE_WINS = {"tile-41", "tile-55", "exit"}  # organizer's decision, see the conversion report


@pytest.mark.parametrize("entry", CONVERTED, ids=[e["name"] for e in CONVERTED])
def test_a_converted_tile_meets_the_pictures_edge_points_and_routes_and_has_no_problem(entry):
    """What scripts/convert_tile_pictures.py promises for every tile it turns into shapes."""
    shapes = drawing.canonical_shapes(entry["shapes"])
    assert shapes == entry["shapes"] and entry["iou"] >= 0.9
    design = {"kind": "drawing", "role": entry["role"], "shapes": shapes}
    assert connections.check_design(design) == []
    if entry["name"] in PICTURE_WINS:  # the committee's paths disagree with the picture: it wins
        return
    picture = {"kind": "picture", "paths": entry["paths"]}
    assert connections.design_edges(design) == connections.design_edges(picture)
    assert connections.design_paths(design) == entry["paths"]


def test_where_the_pictures_and_the_committees_paths_disagree_the_picture_wins():
    by_name = {e["name"]: e for e in CONVERTED}
    sides = lambda e: {p["side"] for p in connections.design_edges({"kind": "drawing", **e})}  # noqa: E731
    assert sides(by_name["tile-41"]) == {"north", "east", "west"}  # the stem reaches the top
    assert sides(by_name["tile-55"]) == {"south"}
    assert sides(by_name["exit"]) == {"south"} and by_name["exit"]["role"] == "end"


def test_every_input_a_seeded_tile_links_is_one_the_library_line_rule_sets_offer():
    rule_library.load_bundled()
    library.load_bundled()
    offered = {c["id"] for c in library.link_choices()}
    linked = {k["input"] for d in RescueTileDesign.objects.all() for k in d.links}
    assert linked and linked <= offered


def test_the_links_offered_are_the_ticks_inputs_a_map_enters_in_the_library_line_rule_sets():
    rule_library.load_bundled()
    offered = {c["id"]: c["name"] for c in library.link_choices()}
    assert {
        "in_gap": "Gap",
        "in_intersection": "Intersection",
        "in_seesaw": "Seesaw",
    }.items() <= offered.items()
    assert "in_victims" not in offered and "in_time" not in offered  # lists and the clock


def test_copying_a_picture_gives_a_blank_drawing_and_copying_a_drawing_keeps_its_shapes():
    library.load_bundled()
    picture = RescueTileDesign.objects.get(name="seesaw")
    copy = library.copy_in_library(picture)
    assert (copy.name, copy.kind, copy.builtin, copy.links) == (
        "Copy of seesaw",
        "drawing",
        False,
        [{"input": "in_seesaw", "count": 1}],
    )
    assert copy.shapes == [] and copy.paths == {} and copy.edges == []
    assert set(copy.rule_sets.all()) == set(picture.rule_sets.all())
    copy.shapes = drawing.canonical_shapes([ACROSS])
    copy.role = "normal"
    copy.save()
    again = library.copy_in_library(copy)
    assert again.name == "Copy of Copy of seesaw" and again.shapes == copy.shapes


def test_saving_a_drawing_with_a_loose_end_is_refused_with_the_problem():
    row = RescueTileDesign(
        name="loose", kind="drawing", shapes=[shape(points=((0, 150), (130, 150)))]
    )
    with pytest.raises(ValidationError, match="ends inside the tile"):
        row.full_clean(exclude=["paths"])


def test_a_valid_drawing_gets_its_edge_points_when_it_is_checked():
    row = RescueTileDesign(name="straight", kind="drawing", shapes=[ACROSS])
    row.full_clean(exclude=["paths"])
    assert row.edges == [{"side": "east", "at": 150}, {"side": "west", "at": 150}]


# --- which designs a rule set can use, and what their links become ---------------------------


def design(*rule_sets, links=None):
    return SimpleNamespace(
        links=links or [],
        rule_sets=SimpleNamespace(all=lambda: [SimpleNamespace(pk=p) for p in rule_sets]),
    )


def test_a_rule_set_can_use_the_designs_tagged_with_it_or_with_its_library_original():
    tagged, other, untagged = design(1), design(2), design()
    stage_copy = SimpleNamespace(pk=10, source_id=1)
    assert sets.usable_designs([tagged, other, untagged], stage_copy) == [tagged]
    assert sets.usable_designs(
        [tagged, other, untagged], SimpleNamespace(pk=2, source_id=None)
    ) == [other]
    # no rule set to check: every design, tagged or not
    assert sets.usable_designs([tagged, other, untagged], None) == [tagged, other, untagged]


LAYOUT = {
    "element_types": [{"id": "gap", "name": "Gap", "scored_by": {"input": "in_gap"}}],
    "inputs": {"in_gap": {"enter": "map"}},
}


def test_links_to_inputs_the_rule_set_has_are_kept_and_the_others_are_cleared_with_a_note():
    links = [
        {"input": "in_gap", "count": 2},
        {"input": "in_seesaw", "count": 1},
        {"input": "in_ramp", "count": 0},
    ]
    linked = sets.link_attrs({"links": links}, LAYOUT)
    assert linked.kept == [{"input": "in_gap", "count": 2}]
    assert linked.notes == ["Seesaw: not available with the current rule set"]
    assert [(c.input, c.count) for c in linked.cleared] == [("in_seesaw", 1)]


def test_a_cleared_link_is_named_after_the_element_the_layout_scores_with_it():
    layout = {**LAYOUT, "inputs": {}}  # the rule set lost the input but the type still names it
    assert sets.link_attrs({"links": [{"input": "in_gap", "count": 1}]}, layout).notes == [
        "Gap: not available with the current rule set"
    ]


def test_with_no_rule_set_every_link_is_kept_and_there_are_no_notes():
    links = [{"input": "in_gap", "count": 2}, {"input": "in_obstacle", "count": 3}]
    linked = sets.link_attrs(design(links=links), None)
    assert linked.kept == links and linked.notes == []


@pytest.mark.parametrize(
    "links",
    [
        [{"input": "in_gap", "count": -1}],
        [{"input": "in_gap", "count": 1.5}],
        [{"input": "in_gap", "count": True}],
        [{"input": "in_gap", "count": 100}],
        [{"input": "", "count": 1}],
        [{"count": 1}],
        [{"input": "in_gap"}, {"input": "in_gap"}],
        {"in_gap": 1},
    ],
)
def test_links_must_name_an_input_with_a_whole_number_of_zero_to_ninety_nine(links):
    with pytest.raises(sets.LinksError):
        sets.canonical_links(links)


def test_a_link_with_no_count_is_one_and_a_zero_count_is_no_link():
    assert sets.canonical_links([{"input": "a"}, {"input": "b", "count": 0}]) == [
        {"input": "a", "count": 1}
    ]


# --- the palette --------------------------------------------------------------------------------


def test_a_palette_design_carries_shapes_edges_links_and_the_documents_sides():
    row = RescueTileDesign(
        name="Across",
        kind="drawing",
        shapes=drawing.canonical_shapes([ACROSS]),
        links=[{"input": "in_gap", "count": 1}],
    )
    row.pk = 7
    shown = palette.entry(row)
    assert shown["id"] == "lib-7" and shown["role"] == "normal" and shown["kind"] == "drawing"
    assert shown["edges"] == [{"side": "east", "at": 150}, {"side": "west", "at": 150}]
    assert shown["links"] == [{"input": "in_gap", "count": 1}]
    assert shown["paths"] == {"east": "west", "west": "east"} and shown["svg"].startswith("<svg")


def test_the_notes_name_the_designs_with_a_link_the_rule_set_lacks_and_public_mode_has_none():
    shown = [{"id": "a", "links": [{"input": "in_seesaw", "count": 1}]}, {"id": "b", "links": []}]
    assert palette.notes_for(shown, LAYOUT) == {
        "a": ["Seesaw: not available with the current rule set"]
    }
    assert palette.notes_for(shown, None) == {}


# --- the site admin page ----------------------------------------------------------------------


def test_the_page_loads_the_bundled_tiles_and_filters_them(admin_client):
    page = reverse("rescue_tiles:library")
    assert admin_client.post(page, {"action": "load"}).status_code == 302
    assert RescueTileDesign.objects.count() == len(library.bundled_names())
    body = admin_client.get(page, {"kind": "drawing"}).content.decode()
    assert "<td>tile-11_2" in body and "Gap \u00d7 2" in body and "<td>seesaw" not in body
    body = admin_client.get(page, {"kind": "picture"}).content.decode()
    assert "<td>seesaw" in body and "<td>tile-11_2" not in body


def test_saving_a_tile_sets_its_rule_sets_and_links_with_whole_number_counts(admin_client):
    library.load_bundled()
    tile = RescueTileDesign.objects.get(name="seesaw")
    line = rule_library.library_rows().get(name=LINE)
    url = reverse("rescue_tiles:library_edit", kwargs={"pk": tile.pk})
    data = {
        "name": "renamed",
        "rule_sets": [line.pk],
        "link_inputs": ["in_gap", "in_intersection"],
        "count_in_gap": "1",
        "count_in_intersection": "3",
        "count_in_seesaw": "",  # not ticked: left alone
    }
    assert admin_client.post(url, data).status_code == 302
    tile.refresh_from_db()
    assert tile.name == "seesaw"  # a shipped tile keeps its name
    assert tile.links == [
        {"input": "in_gap", "count": 1},
        {"input": "in_intersection", "count": 3},
    ]
    assert list(tile.rule_sets.all()) == [line]
    assert admin_client.post(url, {**data, "count_in_gap": "1.5"}).status_code == 200
    tile.refresh_from_db()
    assert tile.links[0] == {"input": "in_gap", "count": 1}


def test_only_the_links_a_tile_has_show_a_count_box(admin_client):
    """A count box is asked for per link the tile has; the rest are rendered hidden for the page
    script to show when a link is picked (the boxes used to show for every input on every tile)."""
    library.load_bundled()
    url = lambda tile: reverse("rescue_tiles:library_edit", kwargs={"pk": tile.pk})  # noqa: E731
    plain = RescueTileDesign.objects.get(name="tile-0")
    assert plain.links == []
    body = admin_client.get(url(plain)).content.decode()
    assert 'data-count-for="in_gap"' in body and 'data-count-for="in_gap" hidden' in body
    assert '<div data-count-for="in_gap">' not in body
    gap = RescueTileDesign.objects.get(name="tile-11")
    body = admin_client.get(url(gap)).content.decode()
    assert '<div data-count-for="in_gap">' in body
    assert 'data-count-for="in_intersection" hidden' in body


def test_a_shipped_tile_cannot_be_deleted_but_a_drawing_can(admin_client):
    library.load_bundled()
    shipped = RescueTileDesign.objects.get(name="tile-11")
    drawn = library.copy_in_library(shipped)
    url = lambda d: reverse("rescue_tiles:library_edit", kwargs={"pk": d.pk})  # noqa: E731
    admin_client.post(url(shipped), {"action": "delete"})
    assert RescueTileDesign.objects.filter(pk=shipped.pk).exists()
    admin_client.post(url(drawn), {"action": "delete"})
    assert not RescueTileDesign.objects.filter(pk=drawn.pk).exists()


def test_a_shipped_drawing_can_have_its_shapes_changed_but_keeps_its_name(admin_client):
    library.load_bundled()
    tile = RescueTileDesign.objects.get(name="tile-0")
    url = reverse("rescue_tiles:library_edit", kwargs={"pk": tile.pk})
    down = shape(points=((150, 0), (150, 300)))
    data = {"name": "renamed", "shapes": json.dumps([down]), "role": "normal"}
    assert admin_client.post(url, data).status_code == 302
    tile.refresh_from_db()
    assert tile.name == "tile-0" and tile.shapes[0]["points"] == [[150, 0], [150, 300]]
    assert tile.edges == [{"side": "north", "at": 150}, {"side": "south", "at": 150}]


# --- the bulk rule set action ---------------------------------------------------------------------


def bulk(client, tiles, mode, rule_sets=()):
    return client.post(
        reverse("rescue_tiles:library"),
        {
            "action": "bulk_rule_sets",
            "tiles": [t.pk for t in tiles],
            "mode": mode,
            "rule_sets": rule_sets,
        },
        follow=True,
    )


def said(response):
    return [str(m) for m in response.context["messages"]]


def tags(tile):
    return {r.name for r in tile.rule_sets.all()}


def test_the_bulk_action_replaces_adds_or_removes_rule_sets_on_the_ticked_tiles_only(admin_client):
    library.load_bundled()
    line = rule_library.library_rows().get(name=LINE)
    entry = rule_library.library_rows().get(name=ENTRY)
    a, b, other = (RescueTileDesign.objects.get(name=n) for n in ("tile-0", "tile-1", "tile-2"))
    b.rule_sets.set([line])
    bulk(admin_client, [a, b], "replace", [entry.pk])
    assert (tags(a), tags(b), tags(other)) == ({ENTRY}, {ENTRY}, {LINE, ENTRY})
    response = bulk(admin_client, [a, b], "add", [line.pk])
    assert (tags(a), tags(b)) == ({LINE, ENTRY}, {LINE, ENTRY})
    assert said(response) == ["Changed the rule sets of 2 of 2 tiles."]
    response = bulk(admin_client, [a, b], "add", [line.pk])
    assert said(response) == ["Changed the rule sets of 0 of 2 tiles."]
    response = bulk(admin_client, [a, b, other], "remove", [line.pk, entry.pk])
    assert (tags(a), tags(b), tags(other)) == (set(), set(), set())
    assert said(response) == ["Changed the rule sets of 3 of 3 tiles."]
    bulk(admin_client, [a], "replace")  # replace with none leaves a tile with no rule set
    assert tags(a) == set()


@pytest.mark.parametrize(
    "ticked, mode, said_",
    [
        (False, "add", "Tick the tiles"),
        (True, "add", "Pick the rule sets to add"),
        (True, "swap", None),
    ],
)
def test_the_bulk_action_refuses_no_tiles_no_rule_sets_and_unknown_modes(
    admin_client, ticked, mode, said_
):
    library.load_bundled()
    response = bulk(admin_client, [RescueTileDesign.objects.first()] if ticked else [], mode)
    if said_ is None:
        assert response.status_code == 400
    else:
        assert said_ in said(response)[0]


# --- the tile editor's save ----------------------------------------------------------------------


def post_drawing(client, url, shapes, **extra):
    return client.post(
        url, {"name": "my tile", "shapes": json.dumps(shapes), "role": "normal", **extra}
    )


def test_a_new_drawing_is_saved_with_its_edge_points_and_can_be_edited(admin_client):
    new = reverse("rescue_tiles:library_new")
    assert post_drawing(admin_client, new, [ACROSS]).status_code == 302
    tile = RescueTileDesign.objects.get(name="my tile")
    assert tile.kind == "drawing" and tile.paths == {}
    assert tile.edges == [{"side": "east", "at": 150}, {"side": "west", "at": 150}]
    edit = reverse("rescue_tiles:library_edit", kwargs={"pk": tile.pk})
    down = shape(points=((150, 0), (150, 300)))
    assert post_drawing(admin_client, edit, [down]).status_code == 302
    tile.refresh_from_db()
    assert tile.edges == [{"side": "north", "at": 150}, {"side": "south", "at": 150}]
    assert tile.shapes[0]["points"] == [[150, 0], [150, 300]]


def test_a_start_tile_is_saved_with_its_role_when_it_follows_the_rules(admin_client):
    new = reverse("rescue_tiles:library_new")
    start = [
        shape(points=((150, 150), (300, 150))),
        {"kind": "area", "colour": "#00a551", "points": [[120, 120], [180, 120], [180, 180]]},
    ]
    assert post_drawing(admin_client, new, start, role="start").status_code == 302
    assert RescueTileDesign.objects.get(name="my tile").role == "start"
    again = post_drawing(admin_client, new, [ACROSS], role="start", name="two points")
    assert again.status_code == 200 and not RescueTileDesign.objects.filter(name="two points")


@pytest.mark.parametrize(
    "shapes",
    [
        [shape(width=99)],
        [shape(points=((0, 0), (0, 0)))],
        [{"kind": "marker", "points": [[1, 1]]}],
        [shape(points=((0, 150), (130, 150)))],  # a line that stops inside a normal tile
    ],
)
def test_a_bad_drawing_is_refused_and_nothing_is_saved(admin_client, shapes):
    response = post_drawing(admin_client, reverse("rescue_tiles:library_new"), shapes)
    assert response.status_code == 200 and not RescueTileDesign.objects.exists()


def test_the_preview_draws_the_shapes_and_reads_their_edge_points_joins_and_problems(admin_client):
    url = reverse("rescue_tiles:library_preview")
    body = json.dumps({"shapes": [ACROSS], "role": "normal"})
    got = admin_client.post(url, body, content_type="application/json").json()
    assert got["joins"] == "Connects left and right" and got["svg"].startswith("<svg")
    assert got["edges"] == [{"side": "east", "at": 150}, {"side": "west", "at": 150}]
    assert got["problems"] == []
    loose = json.dumps({"shapes": [shape(points=((0, 150), (130, 150)))]})
    assert admin_client.post(url, loose, content_type="application/json").json()["problems"]
    bad = admin_client.post(url, "{}", content_type="application/json")
    assert bad.status_code == 400


# --- the marker preview ---------------------------------------------------------------------------

SNAP_CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "marker_snap.json").read_text(encoding="utf-8")
)["cases"]


@pytest.mark.parametrize("case", SNAP_CASES, ids=[c["name"] for c in SNAP_CASES])
def test_a_marker_snaps_beside_the_nearest_line_facing_along_it(case):
    got = markers.snap_marker(case["shapes"], case["pointer"])
    want = case["expect"]
    if want is None:
        assert got is None
        return
    assert (got["angle"], got["side"]) == (want["angle"], want["side"])
    assert got["point"] == pytest.approx(want["point"], abs=0.01)


def test_a_snapped_marker_is_read_by_the_route_as_the_hand_it_names():
    """A marker snapped west of a T's stem, facing down, turns the robot that comes down the stem right."""
    bar = shape(points=((0, 150), (300, 150)))
    stem = shape(points=((150, 0), (150, 150)))
    spot = markers.snap_marker(drawing.canonical_shapes([bar, stem]), (140, 60))
    assert spot["side"] == "right"
    marker = {"kind": "marker", "colour": drawing.MARKER_GREEN, **{k: spot[k] for k in ("angle",)}}
    marker["points"] = [spot["point"]]
    routes = connections.design_routes({"kind": "drawing", "shapes": [bar, stem, marker]})
    assert {
        "enter": connections.point("north", 150),
        "exit": connections.point("west", 150),
    } in routes
