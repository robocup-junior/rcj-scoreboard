"""The site checklist library: loading the RCJ templates, who may edit them, and tournament copies."""

import pytest
from django.urls import reverse

from inspection.library import bundled, import_bundled
from inspection.models import ChecklistItem, ChecklistTemplate
from inspection.templates_lib import copy_to_tournament, library_rows, update_from_library
from inspection.tests.editor import editor_data
from inspection.tests.factories import ChecklistTemplateFactory, InspectionFactory

pytestmark = pytest.mark.django_db

LIBRARY = reverse("inspection:library")


def site_rows():
    return ChecklistTemplate.objects.filter(tournament__isnull=True)


def test_load_rcj_templates_is_idempotent(admin_client):
    total = len(bundled())
    response = admin_client.post(LIBRARY, {"action": "load_bundled"}, follow=True)
    assert f"{total} added, 0 updated" in response.content.decode()
    names = set(site_rows().values_list("name", flat=True))
    assert {"Soccer Vision", "Rescue Line", "Rescue Maze", "Rescue Simulation"} <= names
    items = ChecklistItem.objects.filter(checklist__tournament__isnull=True).count()
    assert import_bundled() == (0, 0)
    assert site_rows().count() == total
    assert ChecklistItem.objects.filter(checklist__tournament__isnull=True).count() == items


def test_reloading_restores_an_edited_item_and_keeps_an_added_one(admin_client):
    import_bundled()
    row = site_rows().get(name="Rescue Line")
    item = row.items.get(key="battery_safe")
    item.label = "Changed"
    item.save()
    row.items.create(key="extra", label="Extra", kind="bool", position=99)
    import_bundled()
    assert row.items.get(key="battery_safe").label != "Changed"
    assert row.items.filter(key="extra").exists()


def test_only_site_admin_edits_library(client, host_client, admin_user):
    import_bundled()
    row = site_rows().first()
    edit = reverse("inspection:library_edit", kwargs={"pk": row.pk})
    for url in (LIBRARY, edit):
        assert host_client.get(url).status_code == 403
    assert host_client.post(LIBRARY, {"action": "load_bundled"}).status_code == 403
    assert host_client.post(edit, {"action": "rename", "name": "Hacked"}).status_code == 403
    row.refresh_from_db()
    assert row.name != "Hacked"
    client.logout()
    assert client.get(LIBRARY).status_code == 302
    client.force_login(admin_user)
    assert client.get(LIBRARY).status_code == 200
    client.post(edit, editor_data(row, name="Renamed"))
    row.refresh_from_db()
    assert row.name == "Renamed"


def test_admin_edits_a_library_item(admin_client):
    import_bundled()
    row = site_rows().get(name="Rescue Line")
    item = row.items.get(key="size_cm")
    response = admin_client.post(
        reverse("inspection:library_edit", kwargs={"pk": row.pk}),
        editor_data(
            row, edits={"size_cm": {"label": "Fits in the box", "unit": "cm", "limit": "30"}}
        ),
    )
    assert response.status_code == 302
    item.refresh_from_db()
    assert (item.label, item.limit) == ("Fits in the box", 30.0)


def test_copy_keeps_source_and_items(tournament):
    import_bundled()
    row = site_rows().get(name="Rescue Maze")
    [copy] = copy_to_tournament([row], tournament)
    assert copy.tournament == tournament and copy.source == row
    assert (copy.name, copy.sport) == (row.name, row.sport)
    assert [i.as_dict() for i in copy.items.all()] == [i.as_dict() for i in row.items.all()]
    [again] = copy_to_tournament([row], tournament)
    assert again.name == "Rescue Maze (copy)" and again.source == row
    source_item = row.items.get(key="size_cm")
    source_item.limit = 99
    source_item.save()
    assert copy.items.get(key="size_cm").limit == 25.0


def test_editing_copy_keeps_old_inspection_version(tournament):
    import_bundled()
    [copy] = copy_to_tournament([site_rows().get(name="Rescue Line")], tournament)
    first = copy.current_version()
    inspection = InspectionFactory(checklist_version=first)
    item = copy.items.get(key="size_cm")
    item.limit = 40
    item.save()
    second = copy.current_version()
    assert second.pk != first.pk
    inspection.refresh_from_db()
    assert inspection.checklist_version == first
    first.refresh_from_db()
    old = next(row for row in first.items if row["key"] == "size_cm")
    assert old["limit"] == 25.0
    assert next(c for c in first.criteria() if c.key == "size_cm").limit == 25.0


def test_library_card_copies_to_the_tournament(host_client, tournament):
    url = reverse("inspection:checklists", kwargs={"slug": tournament.slug})
    page = host_client.get(url).content.decode()
    assert "No library checklists match." in page
    import_bundled()
    row = library_rows().get(name="Soccer Infrared")
    response = host_client.post(url, {"action": "copy", "checklist": row.pk})
    assert response.status_code == 302
    copy = ChecklistTemplate.objects.get(tournament=tournament)
    assert copy.source == row and copy.name == "Soccer Infrared"
    assert copy.items.count() == row.items.count()
    page = host_client.get(url).content.decode()
    assert (
        "Open the copy" in page
        and "Copy to tournament"
        not in page.split("Library")[-1].split("Soccer Infrared")[1].split("</tr>")[0]
    )


def test_site_admins_edit_originals_from_the_library_card(admin_client, tournament):
    import_bundled()
    row = library_rows().get(name="Soccer Infrared")
    page = admin_client.get(
        reverse("inspection:checklists", kwargs={"slug": tournament.slug})
    ).content.decode()
    assert reverse("inspection:library_edit", kwargs={"pk": row.pk}) in page


def test_site_library_creates_a_template_and_filters(admin_client):
    import_bundled()
    response = admin_client.post(
        LIBRARY, {"action": "create", "name": "Mine", "league_type": "rescue"}
    )
    assert response.status_code == 302
    assert site_rows().filter(name="Mine", sport="rescue").exists()
    page = admin_client.get(LIBRARY, {"q": "mine", "sport": "rescue"}).content.decode()
    assert "Mine" in page and "Soccer Infrared" not in page


def test_update_from_library_replaces_items_and_keeps_old_versions(tournament):
    import_bundled()
    row = site_rows().get(name="Rescue Line")
    [copy] = copy_to_tournament([row], tournament)
    mine = copy.items.get(key="size_cm")
    mine.limit = 40
    mine.save()
    copy.items.create(key="mine", label="Mine", kind="bool", position=50)
    copy.items.get(key="no_hazards").delete()
    edited = copy.current_version()
    inspection = InspectionFactory(checklist_version=edited)
    update_from_library(copy)
    assert [i.as_dict() for i in copy.items.all()] == [i.as_dict() for i in row.items.all()]
    assert copy.source == row
    assert copy.current_version().pk != edited.pk
    inspection.refresh_from_db()
    assert inspection.checklist_version == edited
    edited.refresh_from_db()
    assert next(r for r in edited.items if r["key"] == "size_cm")["limit"] == 40
    assert any(r["key"] == "mine" for r in edited.items)


def test_update_from_library_needs_a_source(tournament):
    with pytest.raises(ValueError, match="not copied from the library"):
        update_from_library(ChecklistTemplateFactory(tournament=tournament))


def test_editor_button_updates_the_copy(host_client, tournament):
    import_bundled()
    [copy] = copy_to_tournament([site_rows().get(name="Rescue Maze")], tournament)
    url = reverse("inspection:checklist_edit", kwargs={"slug": tournament.slug, "pk": copy.pk})
    assert "Update from the library" in host_client.get(url).content.decode()
    item = copy.items.get(key="size_cm")
    item.limit = 99
    item.save()
    response = host_client.post(url, {"action": "update_from_library"})
    assert response.status_code == 302
    assert copy.items.get(key="size_cm").limit == 25.0
    blank = ChecklistTemplateFactory(tournament=tournament)
    other = reverse("inspection:checklist_edit", kwargs={"slug": tournament.slug, "pk": blank.pk})
    assert "Update from the library" not in host_client.get(other).content.decode()
    assert host_client.post(other, {"action": "update_from_library"}).status_code == 400


def test_library_duplicate_name_says_library(admin_client):
    import_bundled()
    row = site_rows().get(name="Rescue Line")
    edit = reverse("inspection:library_edit", kwargs={"pk": row.pk})
    response = admin_client.post(edit, editor_data(row, name="Rescue Maze"))
    assert response.status_code == 400
    assert "The library already has a checklist called Rescue Maze." in response.content.decode()


def test_updated_counts_only_rows_that_really_changed(admin_client):
    import_bundled()
    row = site_rows().get(name="Rescue Line")
    item = row.items.get(key="battery_safe")
    item.label = "Changed"
    item.save()
    assert import_bundled() == (0, 1)
    assert import_bundled() == (0, 0)


def test_an_admin_template_does_not_stop_the_bundled_ones_from_loading(tournament):
    from core.tests.factories import LeagueFactory
    from inspection.checklists import seed_league_checklist

    ChecklistTemplate.objects.create(name="Mine", sport="soccer")
    league = LeagueFactory(tournament=tournament, abbrev="SV", name="Vision league")
    checklist = seed_league_checklist(league, "vision")
    assert checklist.items.exists()
    assert checklist.source.name == "Soccer Vision"


def test_each_rescue_row_has_its_own_key_and_its_own_items(tournament):
    from inspection.checklists import seed_checklist

    import_bundled()
    keys = {r.name: r.template_key for r in site_rows().filter(sport="rescue")}
    assert keys == {
        "Rescue Line": "rescue_line",
        "Rescue Maze": "rescue_maze",
        "Rescue Simulation": "rescue_simulation",
    }
    maze = seed_checklist(tournament, "rescue_maze")
    assert maze.source.name == "Rescue Maze"
    assert set(maze.items.values_list("key", flat=True)) == set(
        site_rows().get(name="Rescue Maze").items.values_list("key", flat=True)
    )


def test_a_library_name_is_free_per_sport(admin_client):
    ChecklistTemplate.objects.create(name="Shared", sport="soccer")
    response = admin_client.post(
        LIBRARY, {"action": "create", "name": "Shared", "league_type": "rescue"}, follow=True
    )
    assert site_rows().filter(name="Shared").count() == 2
    assert "already has" not in response.content.decode()


SOCCER_SLOTS = [
    {"key": "top", "label": "Top", "required": True},
    {"key": "front", "label": "Front", "required": True},
    {"key": "bottom", "label": "Bottom", "required": True},
]
ROBOT_SLOT = [{"key": "robot", "label": "Robot", "required": True}]


def test_soccer_templates_ask_top_front_bottom_and_a_team_photo():
    import_bundled()
    rows = site_rows().filter(sport="soccer")
    assert rows.count() == 4
    for row in rows:
        assert row.photo_slots == SOCCER_SLOTS and row.team_photo is True, row.name


def test_rescue_templates_ask_a_robot_photo_and_a_team_photo():
    import_bundled()
    for name in ("Rescue Line", "Rescue Maze"):
        row = site_rows().get(name=name)
        assert row.photo_slots == ROBOT_SLOT and row.team_photo is True, name


def test_the_simulation_template_has_no_robot_photo():
    import_bundled()
    row = site_rows().get(name="Rescue Simulation")
    assert row.photo_slots == [] and row.team_photo is True


def test_reloading_restores_edited_slots_and_leaves_copies_alone(tournament):
    import_bundled()
    row = site_rows().get(name="Soccer Vision")
    [copy] = copy_to_tournament([row], tournament)
    assert copy.photo_slots == SOCCER_SLOTS and copy.team_photo is True
    row.photo_slots = [{"key": "side", "label": "Side", "required": False}]
    row.team_photo = False
    row.save()
    assert import_bundled() == (0, 1)
    row.refresh_from_db()
    assert row.photo_slots == SOCCER_SLOTS and row.team_photo is True
    copy.refresh_from_db()
    assert copy.photo_slots == SOCCER_SLOTS


def test_a_copy_and_an_update_carry_the_slots(tournament):
    import_bundled()
    row = site_rows().get(name="Rescue Line")
    [copy] = copy_to_tournament([row], tournament)
    assert copy.photo_slots == ROBOT_SLOT and copy.team_photo is True
    row.photo_slots = [*ROBOT_SLOT, {"key": "side", "label": "Side", "required": False}]
    row.team_photo = False
    row.save()
    update_from_library(copy)
    copy.refresh_from_db()
    assert [s["key"] for s in copy.photo_slots] == ["robot", "side"] and copy.team_photo is False


def test_copying_a_tournament_checklist_carries_the_slots(host_client, tournament):
    import_bundled()
    [original] = copy_to_tournament([site_rows().get(name="Soccer Vision")], tournament)
    host_client.post(
        reverse("inspection:checklists", kwargs={"slug": tournament.slug}),
        {"action": "copy_checklist", "checklist": original.pk},
    )
    clone = ChecklistTemplate.objects.get(tournament=tournament, name="Soccer Vision (copy)")
    assert clone.photo_slots == SOCCER_SLOTS and clone.team_photo is True
