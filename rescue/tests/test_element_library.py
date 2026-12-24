"""The element library: the site rows, a stage's own types, the type form, what a map embeds and
how it is updated, and the re-score step that updates a locked map's types."""

import importlib
import io
import json
import os

import pytest
from auditlog.models import LogEntry
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from PIL import Image

from core.tests.factories import UserFactory
from rescue.constants import RESCUE_STAGE_TYPE_MAZE
from rescue.elements import copies, embed, icons_upload, library
from rescue.elements.forms import ElementTypeForm
from rescue.elements.schema import ElementTypeError, content_hash, validate_type
from rescue.elements.seeds import seed_types
from rescue.judge.perfect import maximum_score
from rescue.maps import format as map_format
from rescue.maps.checks import check_line, check_maze
from rescue.models import RescueElementType, RescueRun
from rescue.rules import library as rule_library
from rescue.rules import rescore
from rescue.rules.models import RescueStageRules
from rescue.rules.service import compute_from_inputs
from rescue.tests.factories import RescueMapFactory, RescueRunFactory
from rescue.tests.line_map_helpers import line_doc
from rescue.tests.rules_helpers import host_client, stage_url
from rescue.tests.views_helpers import _run_stage
from tests.helpers import emptied_filter_bar

pytestmark = pytest.mark.django_db


def site(**changes):
    """A site library row of the Line league."""
    doc = validate_type(
        {"id": "gate", "name": "Gate", "group": "Mine", "league": "line", "placement": "icon"}
        | changes
    )
    row = RescueElementType()
    row.set_document(doc)
    row.save()
    return row


def mine(stage, league="line"):
    return RescueElementType.objects.filter(stage=stage, league=league)


def changed(row, **changes):
    row.set_document(validate_type({**row.document, **changes}))
    row.save()


# --- the site library -------------------------------------------------------------------------


def test_loading_the_bundled_types_is_idempotent_restores_edits_and_leaves_admin_types():
    total = sum(len(seed_types(lg)) for lg in ("line", "maze"))
    assert library.load_bundled() == total
    assert library.load_bundled() == 0
    ramp = library.site_rows("maze").get(name="Ramp")
    changed(ramp, colour="#000000")
    own = site()
    assert library.load_bundled() == 1
    ramp.refresh_from_db()
    assert ramp.document == seed_types("maze")["ramp"]
    assert RescueElementType.objects.get(pk=own.pk).document == own.document
    assert {r.group for r in library.site_rows("maze")} == {
        "Maze victims 2026",
        "Maze victims 2027",
        "Maze common",
    }


@pytest.mark.sweep
def test_the_inputs_a_type_may_link_to_are_the_ones_a_map_fills_with_their_choice_fields():
    rule_library.load_bundled()
    maze = {c["id"]: c for c in library.link_choices("maze")}
    assert {"in_checkpoint", "in_victims", "in_blue"} <= set(maze)
    victims = {f["key"]: dict(f["options"]) for f in maze["in_victims"]["fields"]}
    assert set(victims["type"]) == {"smiley", "other"}
    assert "tile" not in victims  # computed from the map, never fixed by a type
    assert maze["in_checkpoint"]["fields"] == []
    assert "in_stretches" not in {c["id"] for c in library.link_choices("line")}


@pytest.mark.sweep
def test_a_copy_in_the_library_gets_its_own_id_and_name():
    row = site()
    copy = library.copy_in_library(row)
    assert (copy.name, copy.document["id"]) == ("Copy of Gate", "gate-2")
    assert library.copy_in_library(row).name == "Copy of Gate (2)"


# --- a stage's types ---------------------------------------------------------------------------


@pytest.mark.sweep
def test_a_new_stage_gets_a_copy_of_every_group_of_its_league_once_and_keeps_its_own():
    stage = _run_stage()
    tournament = stage.league.tournament
    line = list(mine(stage))
    assert {r.group for r in line} == {"Line common"}
    assert all(r.source and r.source.stage_id is None for r in line)
    (entry,) = LogEntry.objects.filter(changes__has_key="element types", object_pk__isnull=False)[
        :1
    ]
    assert entry.changes["element types"][1].endswith(
        "copied from the site library when the stage was made"
    )
    assert not mine(stage, "maze").exists()
    maze = _run_stage(tournament, stage_type=RESCUE_STAGE_TYPE_MAZE, league=stage.league)
    assert mine(maze, "maze").count() == len(seed_types("maze"))
    sibling = _run_stage(tournament, league=stage.league)
    assert mine(sibling).count() == len(line)  # a stage of the same league has its own set
    assert copies.provision(stage) == 0  # a stage that has some keeps them
    mine(stage).filter(name="Seesaw").delete()
    stage.save()  # saving a stage again never brings back what the host deleted
    assert not mine(stage).filter(name="Seesaw").exists()
    assert mine(sibling).filter(name="Seesaw").exists()


def test_copying_a_group_copies_only_what_is_missing_and_never_clashes_names_or_ids():
    stage = _run_stage()
    row = mine(stage).get(name="Ramp")
    row.delete()
    # the library gained a type of the same id; the host has a type of the same name
    other = site(id="ramp", name="Steep ramp", group="Line common")
    changed(mine(stage).get(name="Seesaw"), name="Ramp")
    made = copies.copy_group(stage, "Line common")
    assert [(r.name, r.document["id"]) for r in made] == [
        ("Ramp (2)", "ramp"),
        ("Steep ramp", "ramp-2"),
    ]
    assert copies.copy_group(stage, "Line common") == []
    assert other.pk in {r.source_id for r in mine(stage)}


def test_update_from_library_replaces_the_copy_and_keeps_its_id():
    stage = _run_stage()
    copy = mine(stage).get(name="Ramp")
    doc = embed.embed(line_doc(["h* h"]), [embed.embedded(copy)])
    source = copy.source
    changed(source, colour="#123456", name="Ramp up")
    copies.update_from_library(copy)
    assert (copy.name, copy.document["colour"], copy.document["id"]) == (
        "Ramp up",
        "#123456",
        "ramp",
    )
    assert [t["colour"] for t in doc["types"] if t["id"] == "ramp"] == ["#e8710a"]
    own = RescueElementType(stage=stage, league="line")
    own.set_document(
        validate_type({"id": "own", "name": "Own", "league": "line", "placement": "icon"})
    )
    with pytest.raises(ValueError, match="no library original"):
        copies.update_from_library(own)


@pytest.mark.sweep
def test_the_migration_hash_is_the_schemas_content_hash():
    """Migration 0005 freezes ``content_hash`` so it needs no schema check; they must agree."""
    migration = importlib.import_module("rescue.migrations.0005_stage_element_types")
    for league in ("line", "maze"):
        for doc in seed_types(league).values():
            assert migration.content_hash(doc) == content_hash(doc)


@pytest.mark.sweep
def test_the_update_adds_missing_types_and_updates_unchanged_copies_but_keeps_those_changed_here():
    stage = _run_stage()
    other = _run_stage(stage.league.tournament, league=stage.league)
    ramp, seesaw = (mine(stage).get(name=n) for n in ("Ramp", "Seesaw"))
    site()  # the library gained a Gate this stage has no copy of
    assert not (copies.changed_here(ramp) or copies.library_newer(ramp))
    changed(seesaw, colour="#111111")
    seesaw.edited = True  # edited here
    seesaw.save()
    assert copies.changed_here(seesaw) and not copies.library_newer(seesaw)
    for source in (ramp.source, seesaw.source):
        changed(source, colour="#222222")  # the library moves on
    assert copies.library_newer(ramp) and copies.library_newer(seesaw)
    plan = copies.plan(stage)
    assert (
        [r.name for r in plan.add],
        [r.name for r in plan.refresh],
        [r.name for r in plan.kept],
    ) == (["Gate"], ["Ramp"], ["Seesaw"])
    assert not copies.plan(stage, {"Elsewhere"})  # only the groups asked for
    assert [r.name for r in copies.plan(stage, {"Mine"}).add] == ["Gate"]
    assert not copies.plan(stage, {"Mine"}).refresh
    copies.apply(stage)
    ramp.refresh_from_db()
    seesaw.refresh_from_db()
    assert ramp.document["colour"] == "#222222" and not copies.library_newer(ramp)
    assert seesaw.document["colour"] == "#111111" and copies.changed_here(seesaw)
    assert mine(stage).filter(name="Gate").exists()
    assert mine(other).get(name="Ramp").document["colour"] != "#222222"  # other stages keep theirs


@pytest.mark.sweep
def test_the_picker_offers_the_stages_types_by_group_as_a_map_embeds_them():
    stage = _run_stage()
    offered = library.types_for_stage(stage)
    assert {t["id"] for t in offered["embedded_defaults"]} == {"floor_change"}
    (group,) = offered["library"]
    assert group["group"] == "Line common"
    ramp = next(t for t in group["types"] if t["id"] == "ramp")
    row = mine(stage).get(name="Ramp")
    assert ramp["source"] == f"stage:{row.pk}" and ramp["hash"]
    embedded = embed.embed(line_doc(["h* h"]), [ramp])["types"]
    assert next(t for t in embedded if t["id"] == "ramp")["source"] == ramp["source"]


# --- embedding and updating --------------------------------------------------------------------


def test_embedding_stamps_the_source_and_hash_and_refuses_built_ins_and_the_other_league():
    doc = line_doc(["h* h"])
    ramp = {**seed_types("line")["ramp"], "source": "library:7"}
    out = embed.embed(doc, [ramp])
    got = next(t for t in out["types"] if t["id"] == "ramp")
    assert (got["source"], got["hash"]) == ("library:7", content_hash(ramp))
    with pytest.raises(ElementTypeError, match="is built in"):
        embed.embed(doc, [{**ramp, "id": "floor_change"}])
    with pytest.raises(ElementTypeError, match="not for this map"):
        embed.embed(doc, [seed_types("maze")["blue"]])
    assert doc["types"] != out["types"]  # the document given is not changed


def test_a_map_lists_the_types_whose_source_changed_and_takes_them():
    source = {**seed_types("line")["ramp"]}
    doc = embed.embed(line_doc(["h* h"]), [{**source, "source": "stage:1"}])
    assert embed.diff_embedded(doc, {"stage:1": source}) == []
    new = validate_type(
        {**source, "colour": "#000000", "link": None, "effects": {"ends_stretch": True}}
    )
    (diff,) = embed.diff_embedded(doc, {"stage:1": new})
    assert (diff["id"], diff["source"]) == ("ramp", "stage:1")
    assert diff["changes"] == [
        "Colour: #e8710a → #000000.",
        "Link: in_ramp → not linked.",
        "Ends a stretch: no → yes.",
    ]
    assert embed.diff_embedded(doc, {}) == []  # a source that is gone changes nothing
    updated = embed.update_embedded(doc, "ramp", new)
    got = next(t for t in updated["types"] if t["id"] == "ramp")
    assert (got["colour"], got["source"], got["hash"]) == (
        "#000000",
        "stage:1",
        content_hash(new),
    )
    assert embed.diff_embedded(updated, {"stage:1": new}) == []
    with pytest.raises(ValueError, match="no type nope"):
        embed.update_embedded(doc, "nope", new)


@pytest.mark.sweep
def test_a_file_cannot_make_a_map_read_another_stages_types():
    mine_ = _run_stage()
    theirs = _run_stage(mine_.league.tournament, league=mine_.league)
    secret = mine(theirs).get(name="Ramp")
    doc = embed.embed(
        line_doc(["h* h"]), [{**embed.embedded(secret), "source": f"stage:{secret.pk}"}]
    )
    assert embed.sources_of(doc, mine_) == {}
    assert list(embed.sources_of(doc, theirs)) == [f"stage:{secret.pk}"]


# --- the type form -----------------------------------------------------------------------------


def form_for(row, **data):
    base = {"name": "Cone", "group": "Mine", "placement": "corner", "colour": "#2563eb"}
    return ElementTypeForm(row, {**base, **data})


def new_row(stage=None):
    return RescueElementType(stage=stage, league="line")


def option(name, state="", shown="", **more):
    """A posted option row of the form."""
    values = {"state": state} if state else {}
    return {"id": name.lower(), "name": name, "values": values, "shown": shown, **more}


def victim_form(row, options, **data):
    base = {
        "name": "Hazmat",
        "placement": "wall",
        "colour": "#b45309",
        "link_input": "in_victims",
        "lv__in_victims__type": "smiley",
        "options_json": json.dumps(options),
    }
    return ElementTypeForm(row, {**base, **data})


def test_a_victim_type_made_from_scratch_stores_its_options_and_scores_without_code():
    rule_library.load_bundled()
    row = RescueElementType(league="maze")
    options = [
        option("Fire", "harmed", "text", text="F"),
        option("Water", "stable", "face_sad"),
        option("Decoy", shown="triangle", none=True),
    ]
    form = victim_form(row, options)
    assert form.is_valid(), form.errors
    doc = form.save().document
    assert doc["link"] == {"input": "in_victims", "values": {"type": "smiley"}}
    assert [(o["name"], o["values"], o["none"]) for o in doc["options"]] == [
        ("Fire", {"state": "harmed"}, False),
        ("Water", {"state": "stable"}, False),
        ("Decoy", {}, True),
    ]
    assert [o["icon"]["kind"] for o in doc["options"]] == ["text", "svg", "svg"]
    # and the form shows what it stored, so a second save changes nothing
    again = ElementTypeForm(row)
    assert victim_form(row, json.loads(again.initial["options_json"])).is_valid()

    rules = rule_library.library_rows().get(name="Rescue Maze 2027")
    types = [*seed_types("maze").values(), embed.embedded(row)]

    def score(chosen):
        document = map_format.read(
            {
                **map_format.empty("maze", width=2, length=2),
                "types": types,
                "elements": [
                    {
                        "id": "v",
                        "type": row.document["id"],
                        "tile": [1, 0, 0],
                        "wall": "north",
                        "option": chosen,
                    },
                    {"id": "s", "type": "start", "tile": [0, 0, 0]},
                ],
            }
        )
        return maximum_score(rules, document)["score"]

    assert score("fire") > score("water") > score("decoy")


def test_the_form_keeps_how_many_and_its_range_and_the_rings_follow_the_options():
    rule_library.load_bundled()
    stage = _run_stage()
    count = {"key": "count", "label": "Count", "kind": "number", "min": 1, "max": 4}
    gate = own_type(stage, fields=[count])
    form = form_for(gate, colour="#000000", counted="on")
    assert form.is_valid(), form.errors
    assert form.save().document["fields"] == [{**count, "show_on_map": False}]
    assert form_for(gate, colour="#000000").is_valid()
    row = RescueElementType(league="maze")
    ringed = victim_form(row, [option("Red", "harmed", "rings", sum="2")])
    assert ringed.is_valid(), ringed.errors
    assert [f["kind"] for f in ringed.save().document["fields"]] == ["rings"]
    plain = victim_form(row, [option("Red", "harmed")])
    assert plain.is_valid() and plain.save().document["fields"] == []


def test_the_form_offers_only_what_applies_to_the_league_and_refuses_both_zone_doors():
    line, maze = form_for(new_row()), form_for(RescueElementType(league="maze"))
    assert line.effect_names == ["ends_stretch", "zone_entrance", "zone_exit"]
    assert maze.effect_names == ["no_entry"]
    assert "role" not in line.fields and "options_json" not in line.fields
    assert "role" in maze.fields and "counted" not in maze.fields
    both = form_for(new_row(), placement="wall", effect_zone_entrance="on", effect_zone_exit="on")
    assert not both.is_valid() and "not both" in " ".join(both.non_field_errors())
    off_the_edge = form_for(new_row(), placement="icon", effect_zone_exit="on")
    assert not off_the_edge.is_valid() and "tile edge" in " ".join(off_the_edge.non_field_errors())


@pytest.mark.parametrize(
    ("change", "field", "said"),
    [
        ({"icon": "text"}, "icon_text", None),
        ({"colour": "blue"}, None, "colour must look like"),
        ({"name": "Taken"}, "name", "already in this group"),
    ],
)
def test_the_form_says_in_a_sentence_what_is_wrong(change, field, said):
    taken = site(name="Taken", id="taken", group="Mine")
    assert taken.pk
    form = form_for(new_row(), **change)
    assert not form.is_valid()
    if said:
        errors = form.errors[field] if field else form.non_field_errors()
        assert said in " ".join(errors)
    else:
        assert field in form.errors


@pytest.mark.parametrize(
    ("options", "said"),
    [
        ([], "at least one option"),
        ([option(" ")], "needs a name"),
        ([option("A", shown="upload")], "choose an SVG or PNG file"),
        ([option("A"), option("a")], "same"),
    ],
)
def test_the_form_says_what_is_wrong_with_an_option(options, said):
    rule_library.load_bundled()
    form = victim_form(RescueElementType(league="maze"), options)
    assert not form.is_valid()
    assert said in " ".join(form.errors.get("options_json", []) + form.non_field_errors())


SVG_FILE = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8" onload="x()">'
    b'<script>alert(1)</script><circle cx="4" cy="4" r="3"/></svg>'
)


def test_the_form_keeps_an_uploaded_icon_cleaned_and_a_second_save_keeps_or_removes_it():
    row = new_row()
    upload = SimpleUploadedFile("fake.png", SVG_FILE, content_type="image/png")  # the name lies
    base = {"name": "Cone", "group": "Mine", "placement": "corner", "colour": "#2563eb"}
    form = ElementTypeForm(row, {**base, "icon": "upload"}, {"icon_file": upload})
    assert form.is_valid(), form.errors
    icon = form.save().document["icon"]
    assert icon["kind"] == "svg" and "<circle" in icon["value"]
    assert "script" not in icon["value"] and "onload" not in icon["value"]
    keep = ElementTypeForm(row, {**base, "icon": "keep"})
    assert keep.is_valid() and keep.save().document["icon"] == icon
    gone = ElementTypeForm(row, {**base, "icon": ""})
    assert gone.is_valid() and gone.save().document["icon"] is None


@pytest.mark.parametrize(
    ("content", "icon"),
    [(b"<?php echo 1;", "upload"), (b"GIF89a", "upload"), (SVG_FILE, "upload")],
)
def test_a_file_that_is_no_icon_is_refused_and_a_missing_one_is_asked_for(content, icon):
    base = {"name": "Cone", "group": "Mine", "placement": "corner", "colour": "#2563eb"}
    if content is SVG_FILE:
        form = ElementTypeForm(new_row(), {**base, "icon": icon})  # picked "upload", no file
        said = "Choose an SVG or PNG"
    else:
        files = {"icon_file": SimpleUploadedFile("icon.svg", content)}
        form = ElementTypeForm(new_row(), {**base, "icon": icon}, files)
        said = "SVG or a PNG"
    assert not form.is_valid()
    assert said in " ".join(form.errors["icon_file"])


def test_a_group_is_picked_from_the_leagues_groups_or_made_in_place_and_a_colour_is_any_hex():
    site(name="Other", id="other", group="Existing")
    form = form_for(new_row())
    offered = [value for value, _ in form.fields["group"].widget.choices]
    assert offered == ["", "Existing", "__new__"]
    made = form_for(
        new_row(), group="__new__", group_new="  Fresh  ", colour="custom", colour_custom="#12AB9F"
    )
    assert made.is_valid(), made.errors
    doc = made.save().document
    assert (doc["group"], doc["colour"]) == ("Fresh", "#12ab9f")
    unnamed = form_for(new_row(), group="__new__", group_new=" ")
    assert not unnamed.is_valid() and "new group" in " ".join(unnamed.errors["group_new"])
    assert form_for(new_row(), group="Existing", group_new="ignored").is_valid()
    odd = form_for(new_row(), colour="custom", colour_custom="")
    assert not odd.is_valid() and "colour must look like" in " ".join(odd.non_field_errors())


def test_an_uploaded_icon_travels_in_the_map_file_and_is_checked_again_on_reading():
    svg = "<svg xmlns='http://www.w3.org/2000/svg'>{}</svg>"
    doc = line_doc(["h* h"])
    gate = {"id": "gate", "name": "Gate", "league": "line", "placement": "icon"}
    gate["icon"] = {"kind": "svg", "value": svg.format("<rect width='4' height='4'/>")}
    read = map_format.read({**doc, "types": [*doc["types"], gate]})
    assert "<rect" in next(t for t in read["types"] if t["id"] == "gate")["icon"]["value"]
    gate["icon"] = {"kind": "svg", "value": svg.format("<g/>")}  # nothing left to draw
    with pytest.raises(map_format.MapFormatError, match=r"Gate|gate"):
        map_format.read({**doc, "types": [*doc["types"], gate]})


# --- pages ------------------------------------------------------------------------------------


def test_the_site_page_loads_the_bundled_types_makes_a_new_one_copies_and_deletes_it(admin_client):
    page = reverse("rescue_elements:library")
    assert admin_client.post(page, {"action": "load"}).status_code == 302
    assert library.site_rows("maze").filter(name="Black tile").exists()
    new = reverse("rescue_elements:library_new", kwargs={"league": "line"})
    data = {"name": "Cone", "group": "Mine", "placement": "icon", "colour": "#2563eb"}
    assert admin_client.post(new, data).status_code == 302
    row = library.site_rows("line").get(name="Cone")
    assert not LogEntry.objects.filter(content_type__model="rescueelementtype").exists()
    entries = admin_client.get(page, {"group": "Mine"}).context["entries"]
    assert [e["row"] for e in entries] == [row]
    assert (
        admin_client.post(
            reverse("rescue_elements:library_copy", kwargs={"pk": row.pk})
        ).status_code
        == 302
    )
    edit = reverse("rescue_elements:library_edit", kwargs={"pk": row.pk})
    assert admin_client.get(edit).status_code == 200
    assert admin_client.get(new).status_code == 200
    assert admin_client.post(edit, {**data, "name": "Cone", "group": ""}).status_code == 302
    assert admin_client.post(edit, {"action": "delete"}).status_code == 302
    assert not library.site_rows("line").filter(pk=row.pk).exists()
    assert (
        admin_client.get(
            reverse("rescue_elements:library_new", kwargs={"league": "tennis"})
        ).status_code
        == 404
    )


def test_a_host_copies_edits_updates_and_deletes_a_stages_types_and_other_stages_keep_theirs(
    client,
):
    stage = _run_stage()
    tournament = stage.league.tournament
    other = _run_stage(tournament, league=stage.league)
    host_client(client, tournament)
    map_ = RescueMapFactory(stage=stage)
    page = stage_url("rescue:stage_map_element_types", stage, map_pk=map_.pk)
    copy = mine(stage).get(name="Ramp")
    untouched = list(mine(other).values_list("name", "document"))
    response = client.get(page)
    assert response.status_code == 200 and response.context["builder_tabs"][2]["active"]
    assert [t["label"] for t in response.context["builder_tabs"]] == [
        "Map",
        "Tile set",
        "Element types",
    ]
    changed(copy.source, colour="#123456")
    client.post(page, {"action": "update", "type": copy.pk})
    copy.refresh_from_db()
    assert copy.document["colour"] == "#123456"
    update = LogEntry.objects.filter(
        content_type__model="rescueelementtype", object_pk=str(copy.pk)
    )
    assert update.latest("timestamp").additional_data["tournament_id"] == tournament.pk
    edit = stage_url("rescue:stage_map_element_type_edit", stage, map_pk=map_.pk, element=copy.pk)
    form = {"name": "Ramp", "group": "Line common", "placement": "icon", "colour": "#000000"}
    assert client.post(edit, form).status_code == 302
    copy.refresh_from_db()
    assert copy.document["colour"] == "#000000" and copy.source_id and copies.changed_here(copy)
    client.post(page, {"action": "copy", "type": copy.pk})
    (again,) = mine(stage).filter(name="Ramp (2)")
    assert again.source is None
    for gone in (again, copy):
        client.post(page, {"action": "delete", "type": gone.pk})
    assert not mine(stage).filter(name__startswith="Ramp").exists()
    client.post(page, {"action": "copy_group", "group": "Line common"})
    assert mine(stage).filter(name="Ramp", source=copy.source).count() == 1
    new = stage_url("rescue:stage_map_element_type_new", stage, map_pk=map_.pk)
    assert client.post(new, {**form, "name": "Cone", "group": "Mine"}).status_code == 302
    assert mine(stage).get(name="Cone").source is None
    assert list(mine(other).values_list("name", "document")) == untouched
    other_map = RescueMapFactory(stage=other)
    foreign = stage_url(
        "rescue:stage_map_element_type_edit", other, map_pk=other_map.pk, element=copy.pk
    )
    assert client.get(foreign).status_code == 404  # a type of another stage is not this stage's
    before = list(mine(stage).values_list("pk", "document"))
    edit_here = stage_url(
        "rescue:stage_map_element_type_edit",
        stage,
        map_pk=other_map.pk,
        element=mine(stage).first().pk,
    )
    assert client.post(edit_here, {**form, "colour": "#999999"}).status_code == 404
    assert (
        client.post(
            stage_url("rescue:stage_map_element_type_new", stage, map_pk=other_map.pk),
            {**form, "name": "Sneaky", "group": "Mine"},
        ).status_code
        == 404
    )  # a map of another stage: nothing is written
    assert list(mine(stage).values_list("pk", "document")) == before


def test_the_sync_posted_for_a_group_adds_and_refreshes_there_and_the_page_says_so_first(client):
    stage = _run_stage()
    host_client(client, stage.league.tournament)
    map_ = RescueMapFactory(stage=stage)
    page = stage_url("rescue:stage_map_element_types", stage, map_pk=map_.pk)
    changed(mine(stage).get(name="Ramp").source, colour="#222222")  # the library moves on
    site(group="Mine")  # and gains a type
    other = site(id="elsewhere", name="Elsewhere", group="Other")
    text = client.get(page, {"group": "Mine"}).context["plan_text"]
    assert "1 new type" in text and "newer version" not in text
    text = client.get(page).context["plan_text"]  # a plain visit keeps the saved filter: Mine
    assert "1 new type" in text
    other_stage = _run_stage(stage.league.tournament, league=stage.league)
    other_map = RescueMapFactory(stage=other_stage)
    seen = client.get(stage_url("rescue:stage_map_element_types", other_stage, map_pk=other_map.pk))
    assert "every group" in seen.context["plan_text"]  # a pick is the stage's own
    client.post(page, {"action": "sync", "group": "Mine"})
    assert mine(stage).filter(name="Gate").exists()
    assert not mine(stage).filter(source=other).exists()  # Other was not asked for
    assert mine(stage).get(name="Ramp").document["colour"] != "#222222"  # nor Line common
    per_type = LogEntry.objects.filter(content_type__model="rescueelementtype")
    summaries = LogEntry.objects.filter(changes__has_key="element types")
    types_before, summaries_before = per_type.count(), summaries.count()
    client.post(page, {"action": "sync", "group": "Line common"})
    assert mine(stage).get(name="Ramp").document["colour"] == "#222222"
    assert summaries.count() == summaries_before + 1  # one entry per sync, not one per type
    assert per_type.count() == types_before
    done = client.post(page, {"action": "sync", "group": "Line common"}, follow=True)
    assert "match the site library" in str(
        list(done.context["messages"])[-1]
    )  # the earlier posts left theirs
    assert summaries.count() == summaries_before + 1  # nothing to do, nothing written
    # a stage with no rules row has no entry to carry a summary: its types are logged one by one
    RescueStageRules.objects.filter(stage=stage).delete()
    changed(mine(stage).get(name="Ramp").source, colour="#555555")
    types_before = per_type.count()
    client.post(page, {"action": "sync", "group": "Line common"})
    assert mine(stage).get(name="Ramp").document["colour"] == "#555555"
    assert per_type.count() > types_before
    assert "match the site library" in client.get(page, {"group": "Mine"}).context["plan_text"]
    # only a copy changed here differs: nothing to do, and the page does not say it matches
    ramp = mine(stage).get(name="Ramp")
    changed(ramp, colour="#333333")
    ramp.edited = True
    ramp.save()
    changed(ramp.source, colour="#444444")
    text = client.get(page, {"group": "Line common"}).context["plan_text"]
    assert text == "Ramp was changed here and keeps the edits."


def test_a_maze_builder_has_a_map_and_an_element_types_tab_only(client):
    stage = _run_stage(stage_type=RESCUE_STAGE_TYPE_MAZE)
    host_client(client, stage.league.tournament)
    map_ = RescueMapFactory(stage=stage)
    for name in ("rescue:stage_map_element_types", "rescue:stage_map_editor"):
        tabs = client.get(stage_url(name, stage, map_pk=map_.pk)).context["builder_tabs"]
        assert [t["label"] for t in tabs] == ["Map", "Element types"]


# --- a changed type reaches the stage's maps ----------------------------------------------------


def own_type(stage, **changes):
    """A type of the stage's own, ``Gate``: an icon unless ``changes`` say otherwise."""
    row = RescueElementType(stage=stage, league="line")
    doc = {"id": "gate", "name": "Gate", "league": "line", "placement": "icon"} | changes
    row.set_document(validate_type(doc))
    row.save()
    return row


def stored(map_):
    map_.refresh_from_db()
    return map_format.read(map_.definition)


def type_of(doc, type_id="gate"):
    return next(t for t in doc["types"] if t["id"] == type_id)


def test_saving_a_type_updates_the_unlocked_maps_and_refuses_a_builder_page_opened_before(client):
    stage = _run_stage()
    host_client(client, stage.league.tournament)
    gate = own_type(stage)
    doc = line_doc(["h* h"], extra_types=[embed.embedded(gate)])  # in the palette, placed nowhere
    open_map = RescueMapFactory(stage=stage, definition=doc, is_finished=True)
    locked = RescueMapFactory(stage=stage, definition=doc)
    RescueRunFactory(stage=stage, map=locked, status=RescueRun.Status.SCORED)
    editor = stage_url("rescue:stage_map_editor", stage, map_pk=open_map.pk)
    page = client.get(editor)

    edit = stage_url(
        "rescue:stage_map_element_type_edit", stage, map_pk=open_map.pk, element=gate.pk
    )
    data = {"name": "Arch", "group": "", "placement": "icon", "colour": "#000000"}
    assert client.post(edit, data).status_code == 302

    now = type_of(stored(open_map))
    assert (now["name"], now["colour"]) == ("Arch", "#000000")
    assert open_map.is_finished  # nothing on the field changed
    assert stored(locked) == doc
    entry = LogEntry.objects.filter(
        content_type__model="rescuemap", object_pk=str(open_map.pk)
    ).latest("timestamp")
    assert entry.actor is not None and entry.additional_data["type_changes"][0]["id"] == "gate"
    offered = client.get(editor).context["map_document"]
    assert type_of(offered)["name"] == "Arch"

    form = page.context["form"]
    post = {name: form[name].value() for name in ("name", "token")}
    post |= {"live_victims": 0, "dead_victims": 0, "definition_json": json.dumps(doc)}
    assert client.post(editor, post).status_code == 409
    assert type_of(stored(open_map))["name"] == "Arch"


def test_a_save_takes_newer_types_and_keeps_what_the_map_changed_in_its_copy(client):
    """A page that never met a conflict: a new map, or a restored draft."""
    stage = _run_stage()
    host_client(client, stage.league.tournament)
    gate = own_type(stage)
    arch = own_type(stage, id="arch", name="Arch", link={"input": "in_ramp"})
    old = line_doc(["h* h"], extra_types=[embed.embedded(gate), embed.embedded(arch)])
    type_of(old, "arch")["link"] = None  # unlinked on this map only
    map_ = RescueMapFactory(stage=stage, definition=old)
    changed(gate, colour="#000000")  # behind the map's back: nothing updated it
    editor = stage_url("rescue:stage_map_editor", stage, map_pk=map_.pk)
    form = client.get(editor).context["form"]
    post = {name: form[name].value() for name in ("name", "token")}
    post |= {"live_victims": 0, "dead_victims": 0, "definition_json": json.dumps(old)}
    assert client.post(editor, post).status_code == 302
    after = stored(map_)
    assert type_of(after)["colour"] == "#000000" and type_of(after, "arch")["link"] is None


def test_a_copy_brought_from_another_stage_counts_as_this_stages_type_of_that_id():
    stage = _run_stage()
    gate = own_type(stage)
    foreign = {**embed.embedded(gate), "source": "stage:999999"}  # as Save As leaves it
    map_ = RescueMapFactory(stage=stage, definition=line_doc(["h* h"], extra_types=[foreign]))
    changed(gate, colour="#000000")
    assert embed.update_stage_maps(stage, [gate]) == 1
    assert type_of(stored(map_))["colour"] == "#000000"


@pytest.mark.parametrize(
    ("placement", "key", "spots"),
    [("wall", "wall", map_format.SIDES), ("corner", "corner", map_format.CORNERS)],
)
def test_a_type_moved_to_an_edge_or_corner_takes_free_ones_and_shares_on_a_full_tile(
    placement, key, spots
):
    stage = _run_stage()
    types = [own_type(stage, id=f"t{n}", name=f"T{n}") for n in range(5)]
    doc = line_doc(
        ["h* h"],
        {(0, 0): {"t0": True}, (1, 0): {t.document["id"]: True for t in types}},
        extra_types=[embed.embedded(t) for t in types],
    )
    map_ = RescueMapFactory(stage=stage, definition=doc, is_finished=True)
    for row in types:
        changed(row, placement=placement)
    assert embed.update_stage_maps(stage, types) == 1

    after = stored(map_)
    assert not map_.is_finished  # elements moved: the field needs checking again
    assert [e["id"] for e in after["elements"]] == [e["id"] for e in doc["elements"]]
    full = [e[key] for e in after["elements"] if e["tile"] == [1, 0, 0]]
    assert set(full[:4]) == set(spots) and full[4] in spots
    (stacked,) = [p for p in check_line(after, None, None) if p.code == "stacked"]
    assert (stacked.level, stacked.element) == ("must", after["elements"][-1]["id"])

    for row in types:  # and back onto the tile: no edge or corner stays behind
        changed(row, placement="icon")
    embed.update_stage_maps(stage, types)
    assert not any(key in e for e in stored(map_)["elements"])


def test_a_value_the_type_no_longer_takes_is_reset_and_named_until_the_organizer_deals_with_it():
    stage = _run_stage()
    field = {"key": "size", "label": "Size", "kind": "choice", "options": ["small", "big"]}
    gate = own_type(stage, fields=[field])
    doc = line_doc(["h* h"], {(1, 0): {"gate": True}}, extra_types=[embed.embedded(gate)])
    doc["elements"][0]["attrs"] = {"size": "big"}
    map_ = RescueMapFactory(stage=stage, definition=doc)
    changed(gate, fields=[{**field, "options": ["small", "medium"]}])
    embed.update_stage_maps(stage, [gate])

    after = stored(map_)  # and the note is part of the stored map
    (element,) = after["elements"]
    assert element["attrs"] == element["reset"] == {"size": "small"}
    (note,) = [p for p in check_line(after, None, None) if p.code == "value-reset"]
    assert (note.level, note.element) == ("note", element["id"])
    assert note.message == "Gate on (2, 1): the element type changed, so Size is now small."

    element["attrs"]["size"] = "medium"  # the organizer picks another value
    assert "reset" not in map_format.read(after)["elements"][0]


def test_removing_renaming_and_moving_options_carries_the_placed_elements():
    cognitive, smiley = seed_types("maze")["cognitive"], seed_types("maze")["smiley"]
    doc = map_format.read(
        {
            **map_format.empty("maze", width=3, length=2),
            "types": [cognitive],
            "elements": [
                {
                    "id": f"v{x}",
                    "type": "cognitive",
                    "tile": [x, 0, 0],
                    "wall": "north",
                    "option": chosen,
                    "attrs": {"rings": rings},
                }
                for x, (chosen, rings) in enumerate(
                    [("stable", ["G", "Y", "Y", "Y", "Y"]), ("harmed", ["B", "Y", "Y", "Y", "Y"])]
                )
            ],
        }
    )
    harmed, stable, unharmed, fake = cognitive["options"]
    moved = {**cognitive, "options": [fake, {**stable, "name": "Calm"}, harmed, unharmed]}
    after = embed.update_embedded(doc, "cognitive", moved)
    assert [e["option"] for e in after["elements"]] == ["stable", "harmed"]
    assert after["elements"] == doc["elements"]  # nothing on the map changes

    gone = {**cognitive, "options": [unharmed, harmed, fake]}
    after = embed.update_embedded(doc, "cognitive", gone)
    first, second = after["elements"]
    assert (first["option"], first["reset"]) == ("unharmed", {"option": "unharmed"})
    assert "reset" not in second and second["attrs"] == doc["elements"][1]["attrs"]
    assert sum({"B": 2, "G": 1, "Y": 0, "R": -1, "K": -2}[c] for c in first["attrs"]["rings"]) == 0
    (note,) = [p for p in check_maze(map_format.read(after), None, None) if p.code == "value-reset"]
    assert note.message.endswith("the element type changed, so it is now Unharmed.")

    after = embed.update_embedded(after, "cognitive", {**smiley, "options": []})
    assert not any("option" in e for e in after["elements"])


def test_loading_the_bundled_types_leaves_one_an_admin_saved_on_the_form():
    library.load_bundled()
    ramp = library.site_rows("line").get(name="Ramp")
    form = form_for(
        ramp, name="Ramp", group=ramp.group, placement="icon", link_input="", colour="#000000"
    )
    assert form.is_valid(), form.errors
    form.save()
    assert library.load_bundled() == 0
    ramp.refresh_from_db()
    assert ramp.document["colour"] == "#000000"


def test_a_stage_of_types_with_many_uploaded_icons_stays_well_below_the_save_limit():
    rule_library.load_bundled()
    noise = io.BytesIO()
    Image.frombytes("RGBA", (120, 120), os.urandom(120 * 120 * 4)).save(noise, "PNG")
    assert len(noise.getvalue()) < icons_upload.MAX_BYTES
    row = RescueElementType(league="maze")
    rows = [option(f"O{n}", "harmed", "upload") for n in range(16)]
    files = {
        f"option_file_o{n}": SimpleUploadedFile(f"{n}.png", noise.getvalue()) for n in range(16)
    }
    form = victim_form(row, rows)
    form = ElementTypeForm(row, form.data, files)
    assert form.is_valid(), form.errors
    icons_size = sum(len(o["icon"]["value"]) for o in form.save().document["options"])
    # ten such types, 160 icons that do not compress, still leave a save room to spare
    assert 10 * icons_size < settings.DATA_UPLOAD_MAX_MEMORY_SIZE * 0.6


def test_update_from_the_site_library_reaches_the_maps_one_type_or_all_at_once(client):
    stage = _run_stage()
    host_client(client, stage.league.tournament)
    ramp = mine(stage).get(name="Ramp")
    map_ = RescueMapFactory(
        stage=stage, definition=embed.embed(line_doc(["h* h"]), [embed.embedded(ramp)])
    )
    page = stage_url("rescue:stage_map_element_types", stage, map_pk=map_.pk)
    for colour, data in (
        ("#111111", {"action": "update", "type": ramp.pk}),
        ("#222222", {"action": "sync"}),
    ):
        changed(ramp.source, colour=colour)
        assert client.post(page, data).status_code == 302
        assert type_of(stored(map_), "ramp")["colour"] == colour


# --- re-scoring a locked map's types ----------------------------------------------------------


def _locked_map_with_a_gate_that_does_not_end_a_stretch(stage):
    """A Line map embedding the host's ``Gate`` (no effect) on tiles 1 and 3, one judged run."""
    gate = RescueElementType(stage=stage)
    gate.set_document(
        validate_type({"id": "gate", "name": "Gate", "league": "line", "placement": "icon"})
    )
    gate.save()
    doc = line_doc(
        ["h* h h h h"],
        {(1, 0): {"gate": True}, (3, 0): {"gate": True}},
        extra_types=[embed.embedded(gate)],
    )
    map_ = RescueMapFactory(stage=stage, definition=doc)
    run = RescueRunFactory(stage=stage, map=map_)
    inputs = {"list1": {"last": {"lop": 1}}, "in_exit": True}  # the exit: the stretch counts
    submitted = {"by": {"id": 0}, "at": "2026-12-17T10:00:00+00:00"}  # only those are re-scored
    log = {"v": 2, "inputs": inputs, "clock": {"seconds": 60}}
    run.judge_log = {**log, "submitted": submitted}
    for name, value in compute_from_inputs(run, log).items():
        setattr(run, name, value)
    run.status = RescueRun.Status.SCORED
    run.save()
    return gate, map_, run


def test_a_locked_maps_types_change_only_through_the_rescore_step_which_is_audited(client):
    stage = _run_stage()
    host_client(client, stage.league.tournament)
    gate, map_, run = _locked_map_with_a_gate_that_does_not_end_a_stretch(stage)
    assert embed.rescore_candidates(stage) == []
    changed(gate, effects={"ends_stretch": True})  # the host fixes the type: a gate cuts a stretch
    (candidate,) = embed.rescore_candidates(stage)
    assert candidate["map"] == map_ and candidate["changes"][0]["id"] == "gate"
    geometry = ("size", "start", "tiles", "tile_set", "elements", "walls")
    before_geometry = {k: map_.definition[k] for k in geometry}

    url = stage_url("rescue:stage_rescore", stage) + "?judged=1"
    plain = client.get(url)
    assert [u["chosen"] for u in plain.context["map_updates"]] == [False]
    assert [r.new["score"] for r in plain.context["rows"]] == [run.score]
    ticked = client.get(url + f"&update_maps={map_.pk}")
    (row,) = ticked.context["rows"]
    assert row.changed and row.new["score"] != run.score  # the same run, scored on the new type
    token = {"rules_hash": ticked.context["rules_hash"], "judged": "1", "update_maps": map_.pk}

    assert client.post(url, {**token, "reason": " "}).status_code == 400
    old_score = run.score
    assert client.post(url, {**token, "reason": "The gate ends a stretch"}).status_code == 302
    run.refresh_from_db()
    map_.refresh_from_db()
    assert run.score == row.new["score"] != old_score
    types = {t["id"]: t for t in map_format.read(map_.definition)["types"]}
    assert types["gate"]["effects"]["ends_stretch"] is True
    assert {k: map_.definition[k] for k in geometry} == before_geometry
    entry = LogEntry.objects.filter(content_type__model="rescuemap", object_pk=str(map_.pk)).latest(
        "timestamp"
    )
    assert entry.additional_data["reason"] == "The gate ends a stretch"
    assert entry.additional_data["type_changes"][0]["id"] == "gate"
    assert entry.actor is not None and embed.rescore_candidates(stage) == []


def test_rescoring_a_locked_map_moves_a_placed_type_onto_an_edge():
    stage = _run_stage()
    gate, map_, _run = _locked_map_with_a_gate_that_does_not_end_a_stretch(stage)
    changed(gate, placement="wall")
    assert embed.update_stage_maps(stage, [gate]) == 0  # judged runs: only re-scoring may
    assert embed.save_updated_types(map_, user=UserFactory(), reason="r")
    assert all(e["wall"] for e in stored(map_)["elements"])


@pytest.mark.sweep
def test_ticking_no_map_leaves_its_types_alone_and_scores_the_run_on_the_stored_map():
    stage = _run_stage()
    gate, map_, _run = _locked_map_with_a_gate_that_does_not_end_a_stretch(stage)
    changed(gate, effects={"ends_stretch": True})
    assert rescore.apply(stage, user=UserFactory(), reason="r", judged=True) == 0
    map_.refresh_from_db()
    types = {t["id"]: t for t in map_format.read(map_.definition)["types"]}
    assert types["gate"]["effects"]["ends_stretch"] is False
    maps = {map_.pk: embed.updated_map_for_rescoring(map_)}
    assert rescore.apply(stage, user=UserFactory(), reason="r", judged=True, maps=maps) == 1
    map_.refresh_from_db()
    assert (
        map_format.read(map_.definition)["types"][-1]["effects"]["ends_stretch"] is False
    )  # in memory only


def test_the_site_page_keeps_working_with_its_league_filter_set_and_restores_it(admin_client):
    page = reverse("rescue_elements:library")
    admin_client.post(page, {"action": "load"})
    for query in ({"league": "maze"}, {}):  # the plain second visit restores the saved filter
        response = admin_client.get(page, query)
        assert response.status_code == 200
        assert response.context["entries"]
        assert {e["row"].league for e in response.context["entries"]} == {"maze"}
        assert "Rescue Maze" in str(response.context["chips"])
    # Unticking the last box sends the bar's form with no box ticked.
    emptied = emptied_filter_bar(response)
    response = admin_client.get(page, emptied)
    assert {e["row"].league for e in response.context["entries"]} == {"line", "maze"}
    assert {e["row"].league for e in admin_client.get(page).context["entries"]} == {"line", "maze"}
    # A ticked group rides beside those empty inputs; a type with no group stays out of it.
    new = reverse("rescue_elements:library_new", kwargs={"league": "maze"})
    data = {"name": "Loose", "group": "", "placement": "icon", "colour": "#2563eb"}
    assert admin_client.post(new, data).status_code == 302
    ticked = admin_client.get(page, {**emptied, "group": ["", "Maze common"]})
    assert {e["row"].group for e in ticked.context["entries"]} == {"Maze common"}
    no_group = next(v for v, text in ticked.context["group_choices"] if text == "No group")
    ticked = admin_client.get(page, {**emptied, "group": ["", no_group]})
    assert [e["row"].name for e in ticked.context["entries"]] == ["Loose"]
