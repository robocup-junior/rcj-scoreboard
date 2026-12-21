"""A Line stage's own tiles (Shape 40): the copies a new stage gets from the site library, the rule
change that makes links to missing inputs none, "Update from the site library", copying a
tournament, and the Tile set tab of the map builder (list, filter, form, bulk bar)."""

import json

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.urls import reverse

from core.rule_graph import model as graph_model
from core.setup.copy_tournament import copy_setup
from core.tests.factories import TournamentFactory
from rescue.constants import RESCUE_STAGE_TYPE_MAZE
from rescue.league_provisioning import provision_rescue_league
from rescue.maps.tile_library import library, stage_tiles
from rescue.models import RescueTileDesign
from rescue.rules.models import RescueRuleSet, RescueStageRules
from rescue.tests.factories import RescueMapFactory
from rescue.tests.line_map_helpers import line_doc
from rescue.tests.views_helpers import _rescue_league, _run_stage
from tests.helpers import emptied_filter_bar

pytestmark = pytest.mark.django_db

LINE, ENTRY = "Rescue Line 2026", "Rescue Line Entry 2026"
ACROSS = {
    "kind": "line",
    "colour": "#000000",
    "width": 15,
    "points": [[0, 150], [300, 150]],
}
GAP = [{"input": "in_gap", "count": 1}]


def site_tile(name, labels, **extra):
    return RescueTileDesign.objects.create(
        name=name,
        kind=extra.pop("kind", "drawing"),
        shapes=[ACROSS],
        labels=labels,
        **extra,
    )


def main_stage(tournament, abbrev="RL", kind="line"):
    league = _rescue_league(tournament, abbrev=abbrev)
    provision_rescue_league(league, kind)
    return league.stages.get(name="Main competition")


def mine(stage):
    return stage_tiles.rows(stage)


def names(stage):
    return sorted(mine(stage).values_list("name", flat=True))


def own_rules(tournament, name="My rules"):
    """A rule set made with "New rule set": it has no inputs yet."""
    return RescueRuleSet.objects.create(
        tournament=tournament,
        name=name,
        league_type="line",
        year=2026,
        definition=graph_model.empty_graph("line", name),
    )


def switch_rules(stage, rule_set):
    link = RescueStageRules.objects.get(stage=stage)
    link.rule_set = rule_set
    link.save()


def entries(model, **extra):
    return LogEntry.objects.filter(content_type=ContentType.objects.get_for_model(model), **extra)


# --- a new stage gets its tiles (1, 2, 7) -------------------------------------------------------


def test_a_new_line_stage_copies_the_tiles_labelled_with_its_default_rule_sets_name():
    both = site_tile("Straight", [LINE, ENTRY])
    gap = site_tile("Gap", [LINE], links=GAP)
    site_tile("Entry only", [ENTRY])
    site_tile("Nobody's", ["Other"])
    tournament = TournamentFactory()
    line = main_stage(tournament)
    entry = main_stage(tournament, "RLE", "line_entry")
    assert names(line) == ["Gap", "Straight"] and names(entry) == ["Entry only", "Straight"]
    assert (stage_tiles.stage_label(line), stage_tiles.stage_label(entry)) == (LINE, ENTRY)
    copy = mine(line).get(name="Gap")
    assert (copy.source, copy.labels, copy.links, copy.edited) == (gap, [LINE], GAP, False)
    # a copy keeps its library tile's name: the library, and each stage, hold one of that name
    assert mine(line).get(name="Straight").source == mine(entry).get(name="Straight").source == both
    with pytest.raises(Exception, match="rescue_tiledesign_library_name_uniq"):
        site_tile("Gap", [])


def test_later_rule_changes_and_library_edits_add_and_remove_no_tile():
    site_tile("Gap", [LINE], links=GAP)
    stage = main_stage(TournamentFactory())
    before = list(mine(stage).values_list("pk", "name"))
    switch_rules(stage, own_rules(stage.league.tournament))
    for site in library.library_rows():  # the library moves on
        site.name = "Renamed"
        site.save()
    assert list(mine(stage).values_list("pk", "name")) == before


def test_loading_the_tiles_writes_one_summary_entry_and_none_for_the_tiles():
    for n in range(3):
        site_tile(f"T{n}", [LINE])
    stage = main_stage(TournamentFactory())
    assert len(names(stage)) == 3
    assert not entries(RescueTileDesign).exists()
    summary = entries(RescueStageRules, changes__has_key="tiles").get()
    assert "3 tiles copied from the site library (Rescue Line 2026)" in str(summary.changes)
    assert summary.additional_data["tournament_id"] == stage.league.tournament_id


# --- links the rules lack (11) ------------------------------------------------------------------


def test_a_rule_change_makes_links_to_missing_inputs_none_and_logs_one_entry():
    site_tile("Gap", [LINE], links=GAP)
    site_tile("Plain", [LINE])
    stage = main_stage(TournamentFactory())
    switch_rules(stage, own_rules(stage.league.tournament))
    gap, plain = mine(stage).get(name="Gap"), mine(stage).get(name="Plain")
    assert (gap.links, gap.lost_links) == ([], GAP)
    assert (plain.links, plain.lost_links) == ([], [])
    changes = [str(e.changes) for e in entries(RescueStageRules, changes__has_key="tiles")]
    assert sum("rules changed: 1 link on 1 tile became none" in c for c in changes) == 1
    assert not entries(RescueTileDesign).exists()
    switch_rules(stage, own_rules(stage.league.tournament, "Again"))  # nothing left to clear
    assert len(entries(RescueStageRules, changes__has_key="tiles")) == len(changes)


def test_a_tile_copied_in_under_rules_made_from_scratch_arrives_without_links():
    site_tile("Gap", ["Later"], links=GAP)
    stage = main_stage(TournamentFactory())
    switch_rules(stage, own_rules(stage.league.tournament))
    found = stage_tiles.plan(stage, ["Later"], [])
    stage_tiles.apply(stage, found, "Later")
    copy = mine(stage).get(name="Gap")
    assert (copy.links, copy.lost_links) == ([], GAP)


# --- Update from the site library (6, 9) --------------------------------------------------------


def test_update_adds_missing_tiles_updates_unchanged_copies_and_keeps_edited_ones():
    one, two, three = (site_tile(n, [LINE]) for n in ("One", "Two", "Three"))
    other = site_tile("Pic", ["Other"])
    stage = main_stage(TournamentFactory())
    two_copy = mine(stage).get(name="Two")
    two_copy.name, two_copy.edited = "Mine", True
    two_copy.save()
    one.name = "Uno"  # the library moves on: a newer One, a newer Two, a new tile
    one.save()
    two.name = "Dos"
    two.save()
    new = site_tile("Four", [LINE])
    found = stage_tiles.plan(stage, [LINE], [])
    logged = entries(RescueTileDesign).count()
    assert (found.add, [c.name for c, _ in found.refresh], found.kept) == (
        [new],
        ["One"],
        [two_copy],
    )
    done = stage_tiles.apply(stage, found, LINE)
    assert done == "1 added, 1 updated, 1 kept with their edits."
    assert names(stage) == ["Four", "Mine", "Three", "Uno"]
    assert not mine(stage).get(name="Uno").edited and mine(stage).get(name="Three").source == three
    assert stage_tiles.plan(stage, [LINE], []).changes == 0
    # only the labels filtered: another label
    assert stage_tiles.plan(stage, ["Other"], []).add == [other]
    assert stage_tiles.plan(stage, ["Nothing"], []).changes == 0
    assert (
        entries(RescueTileDesign).count() == logged
    )  # one summary entry for the lot, not per tile


# --- a tournament copy keeps the stage's tiles (12) -------------------------------------------


def test_copying_a_tournament_keeps_each_stages_tiles_with_their_edits():
    site_tile("Keep", [LINE])
    site_tile("Drop", [LINE])
    source, target = TournamentFactory(), TournamentFactory()
    stage = main_stage(source)
    kept = mine(stage).get(name="Keep")
    kept.name, kept.edited, kept.labels = "Edited", True, ["Mine"]
    kept.save()
    mine(stage).get(name="Drop").delete()
    drawn = RescueTileDesign.objects.create(
        stage=stage, name="Drawn", kind="drawing", shapes=[ACROSS], labels=[LINE]
    )
    copy_setup(source, target)
    twin = target.leagues.get().stages.get(name="Main competition")
    assert names(twin) == ["Drawn", "Edited"]
    copied = mine(twin).get(name="Edited")
    assert (copied.edited, copied.labels, copied.source) == (True, ["Mine"], kept.source)
    assert mine(twin).get(name="Drawn").source is None and drawn.stage == stage
    assert stage_tiles.stage_label(twin) == LINE
    assert names(stage) == ["Drawn", "Edited"]  # the source tournament is as it was


# --- the Tile set tab (3, 4, 5, 8, 9, 10) -------------------------------------------------------


def page(name, stage, map_, **extra):
    return reverse(
        f"rescue:{name}",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "map_pk": map_.pk,
            **extra,
        },
    )


@pytest.fixture
def tab(host_client, tournament):
    site_tile("Straight", [LINE])
    site_tile("Gap", [LINE], links=GAP)
    site_tile("Other kind", ["Other"])
    stage = _run_stage(tournament)
    map_ = RescueMapFactory(stage=stage, definition=line_doc(["h* h"]))
    stage_tiles_page = page("map_tiles", stage, map_)
    return host_client, stage, map_, stage_tiles_page


def shown(response):
    return sorted(r["design"].name for r in response.context["rows"])


def test_the_tab_lists_the_stages_tiles_starting_on_its_label_and_an_empty_filter_shows_none(tab):
    client, stage, _map, url = tab
    response = client.get(url)
    assert shown(response) == ["Gap", "Straight"] and response.context["plan"].changes == 0
    assert response.context["start_label"] == LINE
    empty = client.get(url, {"label": "Other", "kind": ""})
    assert shown(empty) == [] and [t.name for t in empty.context["plan"].add] == ["Other kind"]
    assert "No tile here matches the filter" in empty.content.decode()
    # Update from the site library copies the library's matching tiles in
    client.post(url, {"action": "update_all", "label": "Other"})
    assert "Other kind" in names(stage)
    assert shown(client.get(url, {"label": "Other"})) == ["Other kind"]
    assert shown(client.get(url, {"label": ""})) == ["Gap", "Other kind", "Straight"]  # every label
    # Unticking the start label sends the bar with no box ticked: every tile, not the start label.
    emptied = emptied_filter_bar(client.get(url))
    assert shown(client.get(url, emptied)) == ["Gap", "Other kind", "Straight"]


def edit_post(client, url, **fields):
    drawing = {"shapes": json.dumps([ACROSS]), "role": "normal"}
    return client.post(url, {"name": "Edited", "labels": [LINE], **drawing, **fields})


def test_editing_a_tile_changes_neither_a_saved_map_nor_the_library_nor_another_stage(tab):
    client, stage, map_, url = tab
    gap = mine(stage).get(name="Gap")
    library_gap = gap.source
    other = main_stage(stage.league.tournament, "RL2")  # another stage, with its own copies
    other_gap = mine(other).get(name="Gap")
    map_definition = json.loads(json.dumps(map_.definition))
    edit = page("map_tile_edit", stage, map_, tile=gap.pk)
    response = edit_post(client, edit, new_labels="Fresh, Rescue Line 2026", link_inputs=[])
    assert response.status_code == 302 and response["Location"] == url
    gap.refresh_from_db()
    assert (gap.name, gap.links, gap.labels, gap.edited) == ("Edited", [], [LINE, "Fresh"], True)
    library_gap.refresh_from_db()
    other_gap.refresh_from_db()
    map_.refresh_from_db()
    assert (library_gap.name, library_gap.links) == ("Gap", GAP)
    assert (other_gap.name, other_gap.links) == ("Gap", GAP)
    assert map_.definition == map_definition
    # the edit is logged on the tournament's Activity as that tile
    logged = entries(RescueTileDesign, object_pk=str(gap.pk)).get(action=LogEntry.Action.UPDATE)
    assert logged.additional_data["tournament_id"] == stage.league.tournament_id
    assert "name" in logged.changes and "labels" in logged.changes


def test_a_tile_keeps_its_name_unique_in_the_stage_but_may_share_it_with_other_stages(tab):
    client, stage, map_, _url = tab
    gap = mine(stage).get(name="Gap")
    edit = page("map_tile_edit", stage, map_, tile=gap.pk)
    clash = edit_post(client, edit, name="straight")
    assert (
        clash.status_code == 200 and "already has a tile named straight" in clash.content.decode()
    )
    other = main_stage(stage.league.tournament, "RL2")
    assert "Gap" in names(other)  # the same name in another stage is fine


def test_saving_a_relinked_tile_clears_its_relink_note(tab):
    client, stage, map_, url = tab
    switch_rules(stage, own_rules(stage.league.tournament))
    gap = mine(stage).get(name="Gap")
    assert gap.lost_links == GAP and shown(client.get(url)) == ["Gap", "Straight"]
    assert client.get(url).context["relink"] == 1
    edit = page("map_tile_edit", stage, map_, tile=gap.pk)
    form_page = client.get(edit)
    assert "which the stage's rules lack" in form_page.content.decode()
    assert "in_gap" not in dict(form_page.context["form"].fields["link_inputs"].choices)
    edit_post(client, edit)
    gap.refresh_from_db()
    assert gap.lost_links == []


def test_deleting_a_tile_leaves_the_library_other_stages_and_saved_maps_and_update_brings_it_back(
    tab,
):
    client, stage, map_, url = tab
    other = main_stage(stage.league.tournament, "RL2")
    gap = mine(stage).get(name="Gap")
    before = json.loads(json.dumps(map_.definition))
    client.post(url, {"action": "delete", "tiles": [gap.pk]})
    assert names(stage) == ["Straight"] and "Gap" in names(other)
    assert library.library_rows().filter(name="Gap").exists()
    map_.refresh_from_db()
    assert map_.definition == before
    assert entries(RescueTileDesign, object_pk=str(gap.pk), action=LogEntry.Action.DELETE).exists()
    client.post(url, {"action": "update_all", "label": LINE})
    assert names(stage) == ["Gap", "Straight"]


def test_ticked_tiles_get_a_label_added_or_removed_at_once(tab):
    client, stage, _map, url = tab
    ids = list(mine(stage).values_list("pk", flat=True))
    client.post(url, {"action": "label_add", "tiles": ids, "label": "  New   label "})
    assert all("New label" in t.labels for t in mine(stage))
    client.post(url, {"action": "label_remove", "tiles": ids[:1], "label": "New label"})
    labels = [("New label" in t.labels) for t in mine(stage).order_by("pk")]
    assert labels == [False, True]
    assert not [t for t in library.library_rows() if "New label" in t.labels]


def test_a_copy_is_a_drawn_tile_and_update_from_library_replaces_an_edited_one(tab):
    client, stage, _map, url = tab
    gap = mine(stage).get(name="Gap")
    client.post(url, {"action": "copy", "tiles": [gap.pk]})
    made = mine(stage).get(name="Copy of Gap")
    assert made.source is None and made.links == GAP
    gap.name, gap.edited = "Mine", True
    gap.save()
    assert next(r for r in client.get(url).context["rows"] if r["design"].pk == gap.pk)[
        "can_update"
    ]
    client.post(url, {"action": "update", "tiles": [gap.pk]})
    gap.refresh_from_db()
    assert (gap.name, gap.edited) == ("Gap", False)


def test_a_new_drawing_belongs_to_the_stage_and_starts_with_its_label(tab):
    client, stage, map_, _url = tab
    new = page("map_tile_new", stage, map_)
    assert client.get(new).context["form"].fields["labels"].initial == [LINE]
    response = client.post(
        new,
        {"name": "Mine", "shapes": json.dumps([ACROSS]), "role": "normal", "labels": [LINE]},
    )
    assert response.status_code == 302
    drawn = mine(stage).get(name="Mine")
    assert (drawn.source, drawn.kind, drawn.labels) == (None, "drawing", [LINE])
    preview = client.post(
        page("map_tile_preview", stage, map_),
        json.dumps({"shapes": [ACROSS]}),
        content_type="application/json",
    )
    assert preview.json()["svg"].startswith("<svg")
    assert not library.library_rows().filter(name="Mine").exists()


def test_the_tab_opens_on_the_stages_label_even_when_no_tile_carries_it(host_client, tournament):
    stage = _run_stage(tournament)  # the library is empty: the stage loaded no tile
    response = host_client.get(page("map_tiles", stage, RescueMapFactory(stage=stage)))
    assert response.status_code == 200 and shown(response) == []
    assert [c["text"] for c in response.context["chips"]] == [LINE]


def test_the_tab_belongs_to_line_stages_only(host_client, tournament):
    stage = _run_stage(tournament, stage_type=RESCUE_STAGE_TYPE_MAZE)
    map_ = RescueMapFactory(stage=stage)
    assert host_client.get(page("map_tiles", stage, map_)).status_code == 404


def test_the_export_downloads_a_pdf_of_the_tiles_the_tab_shows(tab):
    client, _stage, _map, url = tab
    client.post(url, {"action": "update_all", "label": "Other"})  # the stage now holds 3 tiles
    response = client.get(client.get(url).context["pdf_url"])  # the start label's filter travels
    assert response["Content-Type"] == "application/pdf"
    body = response.content.decode("latin-1")
    assert "(Straight) Tj" in body and "(Gap) Tj" in body and "(Other kind) Tj" not in body
    everything = client.get(client.get(url, {"label": ""}).context["pdf_url"])
    assert "(Other kind) Tj" in everything.content.decode("latin-1")


def test_the_export_of_another_stages_map_is_not_found(tab):
    client, stage, _map, _url = tab
    other = RescueMapFactory(stage=_run_stage(league=stage.league))
    assert client.get(page("map_tiles_pdf", stage, other)).status_code == 404


@pytest.mark.parametrize(
    ("key", "scale", "pages"),
    [("sheet", "5", 1), ("sheet", "2", 2), ("full", "", 2), ("a3", "", 2)],
)
def test_the_export_dialog_names_the_pages_and_file_the_download_has(tab, key, scale, pages):
    client, _stage, _map, url = tab
    client.post(url, {"action": "update_all", "label": "Other"})  # 3 tiles, the tab shows 2
    context = client.get(url).context
    query = f"&format={key}" + (f"&scale={scale}" if scale else "")
    response = client.get(context["pdf_url"] + query)
    chosen = {o["key"]: o for o in context["export_options"]}[key]["variants"][scale or "1"]
    assert response.content.decode("latin-1").count("/Type /Page ") == chosen["pages"] == pages
    assert chosen["file"] in response["Content-Disposition"] and context["export_count"] == 2
