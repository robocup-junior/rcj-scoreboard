"""The Line tile library: drawings, the bundled tiles, which designs a rule set can use and what a
design's attributes become under it, and the site admin page's actions."""

from types import SimpleNamespace

import pytest
from django.contrib.staticfiles import finders
from django.urls import reverse

from rescue.maps.tile_library import drawing, library, sets
from rescue.models import RescueTileDesign
from rescue.rules import library as rule_library

pytestmark = pytest.mark.django_db

LINE, ENTRY = "Rescue Line 2026", "Rescue Line Entry 2026"


def stroke(kind="line", points=((10, 10), (100, 10)), width=15):
    return {"kind": kind, "width": width, "points": [list(p) for p in points]}


def sheet(*strokes):
    return {"size_mm": 300, "strokes": list(strokes)}


# --- the drawing -------------------------------------------------------------------------------


def test_a_drawing_is_canonicalized_to_hundredths_and_whole_numbers():
    data = sheet(stroke("polyline", [(10.004, 20.0), (30.456, 40), (50, 60)], width=12.5))
    assert drawing.canonicalize(data)["strokes"] == [
        {"kind": "polyline", "width": 12.5, "points": [[10, 20], [30.46, 40], [50, 60]]}
    ]


@pytest.mark.parametrize(
    "data, said",
    [
        ({"size_mm": 200, "strokes": []}, "300 mm wide"),
        (sheet(stroke("curve")), "line, arc, polyline or marker"),
        (sheet(stroke(width=9)), "10 to 20 mm"),
        (sheet(stroke(points=[(0, 0), (301, 0)])), "outside the 300 mm tile"),
        (sheet(stroke(points=[(0, 0), (5, 5), (9, 9)])), "a line has 2 points"),
        (sheet(stroke(points=[(5, 5), (5, 5)])), "two different points"),
        (sheet(stroke("arc", [(0, 0), (50, 50), (100, 100)])), "not in a straight line"),
        (sheet(stroke("polyline", [(0, 0)])), "at least 2 points"),
        (sheet(stroke(width="15")), "must be a number"),
        (sheet({"kind": "line", "width": 15, "points": [[1, 2, 3], [4, 5]]}), "pair of numbers"),
    ],
)
def test_a_bad_drawing_is_refused_with_a_sentence(data, said):
    with pytest.raises(drawing.DrawingError, match=said):
        drawing.canonicalize(data)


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
    svg = drawing.to_svg(drawing.canonicalize(sheet(stroke("arc", points))))
    assert f'<path d="{path}" stroke-width="15"/>' in svg


def test_a_line_and_a_polyline_are_drawn_in_black_on_white():
    svg = drawing.to_svg(
        drawing.canonicalize(sheet(stroke(), stroke("polyline", [(1, 2), (3, 4), (5, 6)])))
    )
    assert 'viewBox="0 0 300 300"' in svg and 'fill="#fff"' in svg and 'stroke="#000"' in svg
    assert 'd="M10 10L100 10"' in svg and 'd="M1 2L3 4L5 6"' in svg


# --- the bundled tiles ------------------------------------------------------------------------


def test_loading_the_bundled_tiles_is_idempotent_and_tags_the_bundled_line_rule_sets():
    first = library.load_bundled()
    assert first == RescueTileDesign.objects.count() == len(library.bundled_names())
    assert library.load_bundled() == 0
    assert {r.name for r in rule_library.library_rows()} >= {LINE, ENTRY}
    for design in RescueTileDesign.objects.prefetch_related("rule_sets"):
        assert design.builtin and design.kind == "image"
        assert {r.name for r in design.rule_sets.all()} == {LINE, ENTRY}
        assert finders.find(library.PICTURES + design.image), design.image


def test_reloading_restores_a_shipped_tile_but_keeps_its_tags():
    library.load_bundled()
    tile = RescueTileDesign.objects.get(name="tile-11")
    tile.attrs = {"gap": 9}
    tile.save()
    tile.rule_sets.clear()
    assert library.load_bundled() == 1
    tile.refresh_from_db()
    assert tile.attrs == {"gap": 2} and not tile.rule_sets.exists()


@pytest.mark.parametrize(
    "image, gaps, intersections, seesaw",
    [("tile-11.png", 2, 0, 0), ("tile-15.png", 0, 1, 0), ("seesaw.png", 0, 0, 1)],
)
def test_a_seeded_tile_carries_the_attributes_the_editor_gives_it_today(
    image, gaps, intersections, seesaw
):
    library.load_bundled()
    attrs = RescueTileDesign.objects.get(image=image).attrs
    assert (attrs.get("gap", 0), attrs.get("intersection", 0), attrs.get("seesaw", 0)) == (
        gaps,
        intersections,
        seesaw,
    )


def test_the_attributes_offered_are_the_scoring_tile_types_of_the_library_line_rule_sets():
    rule_library.load_bundled()
    offered = {c["id"]: c for c in library.attribute_choices()}
    assert {"gap", "intersection", "seesaw"} <= offered.keys()
    assert offered["ramp"]["flag"] and not offered["gap"]["flag"]
    assert "checkpoint" not in offered  # placed on any tile, scored by no input


def test_copying_a_picture_gives_a_blank_drawing_and_copying_a_drawing_keeps_its_strokes():
    library.load_bundled()
    picture = RescueTileDesign.objects.get(name="tile-11")
    copy = library.copy_in_library(picture)
    assert (copy.name, copy.kind, copy.builtin, copy.attrs) == (
        "Copy of tile-11",
        "drawing",
        False,
        {"gap": 2},
    )
    assert copy.drawing == drawing.EMPTY and copy.paths == {}
    assert set(copy.rule_sets.all()) == set(picture.rule_sets.all())
    copy.drawing = drawing.canonicalize(sheet(stroke()))
    copy.save()
    again = library.copy_in_library(copy)
    assert again.name == "Copy of Copy of tile-11" and again.drawing == copy.drawing


# --- which designs a rule set can use, and what their attributes become -----------------------


def design(*rule_sets, attrs=None):
    return SimpleNamespace(
        attrs=attrs or {},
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
    "element_types": [
        {"id": "gap", "name": "Gap", "scored_by": {"input": "in_gap"}},
        {"id": "seesaw", "name": "Seesaw", "scored_by": None},
    ]
}


def test_attributes_the_rule_set_scores_are_kept_and_the_others_are_cleared_with_a_note():
    linked = sets.link_attrs(
        {"attrs": {"gap": 2, "intersection": 1, "seesaw": 1, "ramp": 0}}, LAYOUT
    )
    assert linked.kept == {"gap": 2}
    assert linked.notes == [
        "Intersection: not available with the current rule set",
        "Seesaw: not available with the current rule set",
    ]
    assert [(c.type_id, c.count) for c in linked.cleared] == [("intersection", 1), ("seesaw", 1)]


def test_with_no_rule_set_every_attribute_is_kept_and_there_are_no_notes():
    linked = sets.link_attrs(design(attrs={"gap": 2, "obstacle": 3}), None)
    assert linked.kept == {"gap": 2, "obstacle": 3} and linked.notes == []


@pytest.mark.parametrize("attrs", [{"gap": -1}, {"gap": 1.5}, {"gap": True}, {"": 1}, [1]])
def test_attributes_must_be_whole_numbers_of_zero_or_more(attrs):
    with pytest.raises(sets.AttrsError):
        sets.canonical_attrs(attrs)


# --- the site admin page ----------------------------------------------------------------------


def test_the_page_loads_the_bundled_tiles_and_filters_them(admin_client):
    page = reverse("rescue_tiles:library")
    assert admin_client.post(page, {"action": "load"}).status_code == 302
    assert RescueTileDesign.objects.count() == len(library.bundled_names())
    body = admin_client.get(page, {"q": "tile-11"}).content.decode()
    assert "tile-11_2" in body and "Gap \u00d7 2" in body and "tile-12" not in body


def test_saving_a_tile_sets_its_rule_sets_and_attributes_as_whole_numbers(admin_client):
    library.load_bundled()
    tile = RescueTileDesign.objects.get(name="tile-11")
    line = rule_library.library_rows().get(name=LINE)
    url = reverse("rescue_tiles:library_edit", kwargs={"pk": tile.pk})
    data = {"name": "renamed", "rule_sets": [line.pk], "attr_gap": "1", "attr_intersection": "0"}
    assert admin_client.post(url, data).status_code == 302
    tile.refresh_from_db()
    assert tile.name == "tile-11"  # a shipped tile keeps its name
    assert tile.attrs == {"gap": 1} and list(tile.rule_sets.all()) == [line]
    assert admin_client.post(url, {**data, "attr_gap": "1.5"}).status_code == 200
    tile.refresh_from_db()
    assert tile.attrs == {"gap": 1}


def test_a_shipped_tile_cannot_be_deleted_but_a_drawing_can(admin_client):
    library.load_bundled()
    shipped = RescueTileDesign.objects.get(name="tile-11")
    drawn = library.copy_in_library(shipped)
    url = lambda d: reverse("rescue_tiles:library_edit", kwargs={"pk": d.pk})  # noqa: E731
    admin_client.post(url(shipped), {"action": "delete"})
    assert RescueTileDesign.objects.filter(pk=shipped.pk).exists()
    admin_client.post(url(drawn), {"action": "delete"})
    assert not RescueTileDesign.objects.filter(pk=drawn.pk).exists()


# --- the tile editor's save ----------------------------------------------------------------------


def post_drawing(client, url, strokes, **extra):
    import json

    return client.post(url, {"name": "my tile", "drawing": json.dumps(sheet(*strokes)), **extra})


def test_a_new_drawing_is_saved_with_the_sides_its_line_joins_and_can_be_edited(admin_client):
    new = reverse("rescue_tiles:library_new")
    assert (
        post_drawing(admin_client, new, [stroke(points=((0, 150), (300, 150)))]).status_code == 302
    )
    tile = RescueTileDesign.objects.get(name="my tile")
    assert tile.kind == "drawing" and tile.paths == {"left": "right", "right": "left"}
    edit = reverse("rescue_tiles:library_edit", kwargs={"pk": tile.pk})
    assert (
        post_drawing(admin_client, edit, [stroke(points=((150, 0), (150, 300)))]).status_code == 302
    )
    tile.refresh_from_db()
    assert tile.paths == {"top": "bottom", "bottom": "top"}
    assert tile.drawing["strokes"][0]["points"] == [[150, 0], [150, 300]]


@pytest.mark.parametrize(
    "strokes",
    [
        [stroke(width=99)],
        [stroke(points=((0, 0), (0, 0)))],
        [{"kind": "marker", "points": [[1, 1]]}],
    ],
)
def test_a_bad_drawing_is_refused_and_nothing_is_saved(admin_client, strokes):
    response = post_drawing(admin_client, reverse("rescue_tiles:library_new"), strokes)
    assert response.status_code == 200 and not RescueTileDesign.objects.exists()


def test_the_preview_draws_the_strokes_and_reads_their_joins(admin_client):
    import json

    url = reverse("rescue_tiles:library_preview")
    body = json.dumps({"drawing": sheet(stroke(points=((0, 150), (300, 150))))})
    got = admin_client.post(url, body, content_type="application/json").json()
    assert got["joins"] == "left-right" and got["svg"].startswith("<svg")
    bad = admin_client.post(url, "{}", content_type="application/json")
    assert bad.status_code == 400
