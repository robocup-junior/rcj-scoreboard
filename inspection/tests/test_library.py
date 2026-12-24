"""The site checklist library: loading the RCJ templates, who may edit them, and tournament copies."""

import pytest
from django.urls import reverse

from core.tests.factories import TournamentFactory
from inspection import checklists as lists
from inspection.library import bundled, import_bundled
from inspection.models import ChecklistItem, ChecklistTemplate
from inspection.templates_lib import copy_to_tournament, library_rows, update_from_library
from inspection.tests.editor import editor_data
from inspection.tests.factories import ChecklistTemplateFactory, InspectionFactory

pytestmark = pytest.mark.django_db

LIBRARY = reverse("inspection:library")
SOCCER = ("vision", "infrared", "entry_sk", "entry_ir")


def site_rows():
    return ChecklistTemplate.objects.filter(tournament__isnull=True)


def bundled_items(key):
    return next(t for t in bundled() if t["template_key"] == key)["items"]


# IN-024: Soccer rules 2026 for Vision and Infrared, Entry rules 2026 for the Entry leagues.
@pytest.mark.sweep
@pytest.mark.parametrize("key", SOCCER)
def test_every_soccer_default_cites_its_rule_and_ships_pending_review(key):
    items = bundled_items(key)
    assert [i["key"] for i in items if not (i["rule"] and i["pending_review"])] == []


# IN-028: the communication module is a 2v2 item (Soccer rules 3.2, 7.1); Entry is 1v1.
@pytest.mark.sweep
@pytest.mark.parametrize("key", SOCCER)
def test_only_the_2v2_leagues_ask_for_the_communication_module(key):
    keys = {item["key"] for item in bundled_items(key)}
    two_v_two = not key.startswith("entry")
    assert ("comm_module" in keys, "not_22_robot" in keys) == (two_v_two, not two_v_two)


def _delete_url(row):
    return reverse("inspection:library_delete", kwargs={"pk": row.pk})


SOCCER_SLOTS = [
    {"key": "top", "label": "Top", "required": True},
    {"key": "front", "label": "Front", "required": True},
    {"key": "bottom", "label": "Bottom", "required": True},
]
ROBOT_SLOT = [{"key": "robot", "label": "Robot", "required": True}]


def test_the_site_library_loads_edits_and_deletes_for_a_site_admin_only(
    client, admin_user, host, tournament
):
    """Slow on purpose: loading the RCJ templates is the cost, so the admin flows (load, reload,
    edit, create, rename, delete) and who may do them share one library."""
    client.force_login(admin_user)
    total = len(bundled())
    response = client.post(LIBRARY, {"action": "load_bundled"}, follow=True)
    assert f"{total} added, 0 updated" in response.content.decode()
    names = set(site_rows().values_list("name", flat=True))
    assert {"Soccer Vision", "Rescue Line", "Rescue Maze", "Rescue Simulation"} <= names
    items = ChecklistItem.objects.filter(checklist__tournament__isnull=True).count()
    assert import_bundled() == (0, 0), "loading twice adds nothing"
    assert site_rows().count() == total
    assert ChecklistItem.objects.filter(checklist__tournament__isnull=True).count() == items

    # Reloading restores an edited item and keeps an added one.
    line = site_rows().get(name="Rescue Line")
    item = line.items.get(key="battery_safe")
    item.label = "Changed"
    item.save()
    line.items.create(key="extra", label="Extra", kind="bool", position=99)
    import_bundled()
    assert line.items.get(key="battery_safe").label != "Changed"
    assert line.items.filter(key="extra").exists()

    # Reloading restores edited slots and leaves copies alone.
    vision = site_rows().get(name="Soccer Vision")
    [vision_copy] = copy_to_tournament([vision], tournament)
    assert vision_copy.photo_slots == SOCCER_SLOTS and vision_copy.team_photo is True
    vision.photo_slots = [{"key": "side", "label": "Side", "required": False}]
    vision.team_photo = False
    vision.save()
    assert import_bundled() == (0, 1)
    vision.refresh_from_db()
    assert vision.photo_slots == SOCCER_SLOTS and vision.team_photo is True
    vision_copy.refresh_from_db()
    assert vision_copy.photo_slots == SOCCER_SLOTS

    # Only a site admin edits and deletes the library.
    sim = site_rows().get(name="Rescue Simulation")
    edit = reverse("inspection:library_edit", kwargs={"pk": sim.pk})
    client.force_login(host)
    for url in (LIBRARY, edit):
        assert client.get(url).status_code == 403
    assert client.post(LIBRARY, {"action": "load_bundled"}).status_code == 403
    assert client.post(edit, {"action": "rename", "name": "Hacked"}).status_code == 403
    assert client.post(_delete_url(sim)).status_code == 403
    client.logout()
    assert client.get(LIBRARY).status_code == 302
    assert client.post(_delete_url(sim)).status_code == 302
    sim.refresh_from_db()
    assert sim.name != "Hacked"
    client.force_login(admin_user)
    assert client.get(LIBRARY).status_code == 200
    client.post(edit, editor_data(sim, name="Renamed"))
    sim.refresh_from_db()
    assert sim.name == "Renamed"

    # An admin edits a library item; a template cannot take another one's name.
    response = client.post(
        reverse("inspection:library_edit", kwargs={"pk": line.pk}),
        editor_data(
            line, edits={"size_cm": {"label": "Fits in the box", "unit": "cm", "limit": "30"}}
        ),
    )
    assert response.status_code == 302
    size = line.items.get(key="size_cm")
    assert (size.label, size.limit) == ("Fits in the box", 30.0)
    taken = client.post(
        reverse("inspection:library_edit", kwargs={"pk": line.pk}),
        editor_data(line, name="Rescue Maze"),
    )
    assert taken.status_code == 400
    line.refresh_from_db()
    assert line.name == "Rescue Line"

    # The page offers a confirmed delete on every row.
    html = client.get(LIBRARY).content.decode()
    form = html.split(f'action="{_delete_url(line)}"')[1].split("</form>")[0]
    assert "data-confirm=" in form and "csrfmiddlewaretoken" in form
    assert html.count("data-confirm-danger") == site_rows().count()

    # The site library creates a template and filters; a name is free per sport.
    response = client.post(LIBRARY, {"action": "create", "name": "Mine", "league_type": "rescue"})
    assert response.status_code == 302
    assert site_rows().filter(name="Mine", sport="rescue").exists()
    page = client.get(LIBRARY, {"q": "mine", "sport": "rescue"}).content.decode()
    assert "Mine" in page and "Soccer Infrared" not in page
    ChecklistTemplate.objects.create(name="Shared", sport="soccer")
    response = client.post(
        LIBRARY, {"action": "create", "name": "Shared", "league_type": "rescue"}, follow=True
    )
    assert site_rows().filter(name="Shared").count() == 2
    assert "already has" not in response.content.decode()
    mine = site_rows().get(name="Mine")
    edit_mine = reverse("inspection:library_edit", kwargs={"pk": mine.pk})
    assert client.post(edit_mine, editor_data(mine, name="Soccer Infrared")).status_code == 302
    mine.refresh_from_db()
    assert client.post(edit_mine, editor_data(mine, name="Mine")).status_code == 302

    # Delete never reaches a tournament checklist and is post-only.
    [mine] = copy_to_tournament([site_rows().get(name="Mine")], tournament)
    assert client.post(_delete_url(mine)).status_code == 404
    assert client.get(_delete_url(mine)).status_code == 405
    assert ChecklistTemplate.objects.filter(pk=mine.pk).exists()

    # Deleting a library checklist leaves tournament copies working.
    maze = site_rows().get(name="Rescue Maze")
    [maze_copy] = copy_to_tournament([maze], tournament)
    copied_items = [i.as_dict() for i in maze_copy.items.all()]
    response = client.post(_delete_url(maze))
    assert response.status_code == 302 and response.url == LIBRARY
    assert not ChecklistTemplate.objects.filter(pk=maze.pk).exists()
    assert not ChecklistItem.objects.filter(checklist_id=maze.pk).exists()
    maze_copy.refresh_from_db()
    assert maze_copy.source_id is None and not maze_copy.archived
    assert [i.as_dict() for i in maze_copy.items.all()] == copied_items


def test_a_tournament_copy_follows_the_library_and_keeps_its_own_versions(
    host_client, tournament, monkeypatch
):
    """Slow on purpose: loading the RCJ templates is the cost, so copying, updating, slots,
    the pending-review mark and the Update button share one load."""
    url = reverse("inspection:checklists", kwargs={"slug": tournament.slug})
    page = host_client.get(url).content.decode()
    assert "No library checklists match." in page
    import_bundled()
    keys = {r.name: r.template_key for r in site_rows().filter(sport="rescue")}
    assert keys == {
        "Rescue Line": "rescue_line",
        "Rescue Maze": "rescue_maze",
        "Rescue Simulation": "rescue_simulation",
    }
    maze_seeded = lists.seed_checklist(TournamentFactory(), "rescue_maze")
    assert maze_seeded.source.name == "Rescue Maze"
    assert set(maze_seeded.items.values_list("key", flat=True)) == set(
        site_rows().get(name="Rescue Maze").items.values_list("key", flat=True)
    )

    # The library card copies to the tournament.
    row = library_rows().get(name="Soccer Infrared")
    response = host_client.post(url, {"action": "copy", "checklist": row.pk})
    assert response.status_code == 302
    copy = ChecklistTemplate.objects.get(tournament=tournament, name="Soccer Infrared")
    assert copy.source == row and copy.items.count() == row.items.count()
    page = host_client.get(url).content.decode()
    assert (
        "Open the copy" in page
        and "Copy to tournament"
        not in page.split("Library")[-1].split("Soccer Infrared")[1].split("</tr>")[0]
    )

    # A copy keeps its source and items; a second copy gets a free name; the source is not shared.
    maze = site_rows().get(name="Rescue Maze")
    [copy] = copy_to_tournament([maze], tournament)
    assert copy.tournament == tournament and copy.source == maze
    assert (copy.name, copy.sport) == (maze.name, maze.sport)
    assert [i.as_dict() for i in copy.items.all()] == [i.as_dict() for i in maze.items.all()]
    [again] = copy_to_tournament([maze], tournament)
    assert again.name == "Rescue Maze (copy)" and again.source == maze
    source_item = maze.items.get(key="size_cm")
    source_item.limit = 99
    source_item.save()
    assert copy.items.get(key="size_cm").limit == 25.0

    # The editor's button updates the copy from the library; a blank checklist has none.
    edit = reverse("inspection:checklist_edit", kwargs={"slug": tournament.slug, "pk": copy.pk})
    assert "Update from the library" in host_client.get(edit).content.decode()
    item = copy.items.get(key="size_cm")
    item.limit = 77
    item.save()
    response = host_client.post(edit, {"action": "update_from_library"})
    assert response.status_code == 302
    assert copy.items.get(key="size_cm").limit == 99.0
    blank = ChecklistTemplateFactory(tournament=tournament)
    other = reverse("inspection:checklist_edit", kwargs={"slug": tournament.slug, "pk": blank.pk})
    assert "Update from the library" not in host_client.get(other).content.decode()
    assert host_client.post(other, {"action": "update_from_library"}).status_code == 400
    with pytest.raises(ValueError, match="not copied from the library"):
        update_from_library(blank)
    source_item.limit = 25
    source_item.save()

    # Updating replaces the items and keeps the old versions.
    line = site_rows().get(name="Rescue Line")
    [line_copy] = copy_to_tournament([line], tournament)
    assert line_copy.photo_slots == ROBOT_SLOT and line_copy.team_photo is True
    mine = line_copy.items.get(key="size_cm")
    mine.limit = 40
    mine.save()
    line_copy.items.create(key="mine", label="Mine", kind="bool", position=50)
    line_copy.items.get(key="no_hazards").delete()
    edited = line_copy.current_version()
    inspection = InspectionFactory(checklist_version=edited)
    line.photo_slots = [*ROBOT_SLOT, {"key": "side", "label": "Side", "required": False}]
    line.team_photo = False
    line.save()
    update_from_library(line_copy)
    assert [i.as_dict() for i in line_copy.items.all()] == [i.as_dict() for i in line.items.all()]
    assert line_copy.source == line
    assert line_copy.current_version().pk != edited.pk
    inspection.refresh_from_db()
    assert inspection.checklist_version == edited
    edited.refresh_from_db()
    assert next(r for r in edited.items if r["key"] == "size_cm")["limit"] == 40
    assert any(r["key"] == "mine" for r in edited.items)
    line_copy.refresh_from_db()  # the update carries the slots
    assert [s["key"] for s in line_copy.photo_slots] == ["robot", "side"]
    assert line_copy.team_photo is False

    # The pending-review mark follows the library into copies and their editor.
    vision = site_rows().get(name="Soccer Vision")
    [vision_copy] = copy_to_tournament([vision], tournament)
    edit = reverse(
        "inspection:checklist_edit", kwargs={"slug": tournament.slug, "pk": vision_copy.pk}
    )
    page = host_client.get(edit).content.decode()
    assert page.count("data-pending-review") == vision.items.count()
    # The defaults were reviewed: the next bundled file ships without the mark.
    reviewed = [
        {**t, "items": [{**i, "pending_review": False} for i in t["items"]]} for t in bundled()
    ]
    monkeypatch.setattr("inspection.library.bundled", lambda: reviewed)
    import_bundled()
    update_from_library(vision_copy)
    assert "data-pending-review" not in host_client.get(edit).content.decode()


def _vision_entry():
    return next(t for t in bundled() if t["name"] == "Soccer Vision")


def _soccer_vision():
    return site_rows().get(name="Soccer Vision")


def test_the_rulebook_category_is_rebuilt_from_the_bundle_when_its_rows_are_gone(
    admin_client, tournament
):
    """Slow on purpose: loading the bundle is the cost, so a copy, the deletion of every row of
    the category and the rebuild share one library."""
    import_bundled()
    original = _soccer_vision()
    key = original.template_key
    expected = lists.rulebook_criteria(key)
    assert expected

    # A library copy has no rulebook category.
    admin_client.post(reverse("inspection:library_copy", kwargs={"pk": original.pk}))
    copy = site_rows().get(name="Copy of Soccer Vision")
    assert copy.template_key == "" and copy.items.count() == original.items.count()
    assert lists.library_row(key) == original
    assert lists.seed_checklist(TournamentFactory(), key).source == original

    # Deleting every row of the category keeps the rulebook checks; an edited row of another
    # category keeps its edits.
    others_before = set(site_rows().exclude(template_key=key).values_list("pk", flat=True))
    edited = site_rows().exclude(template_key=key).exclude(pk=copy.pk).first()
    item = edited.items.first()
    item.label = "An admin's own wording"
    item.save()
    for row in site_rows().filter(template_key=key):
        admin_client.post(_delete_url(row))
    assert lists.library_row(key) is None
    count = ChecklistTemplate.objects.count()
    assert lists.rulebook_criteria(key) == expected
    assert ChecklistTemplate.objects.count() == count

    # Seeding brings the category back alone, rebuilt from the bundle.
    seeded = lists.seed_checklist(tournament, key)
    restored = site_rows().get(name="Soccer Vision")
    assert restored.template_key == key and seeded.source == restored
    assert lists.library_row(key) == restored
    assert copy.template_key == "" and site_rows().filter(pk=copy.pk).exists()
    item.refresh_from_db()
    assert item.label == "An admin's own wording"
    assert set(site_rows().exclude(template_key=key).values_list("pk", flat=True)) == others_before
    assert ChecklistTemplate.objects.count() == (
        count + len([t for t in bundled() if t["template_key"] == key]) + 1
    )


def test_a_hand_made_row_with_a_bundled_name_becomes_the_category_and_keeps_its_items(tournament):
    original_items = _vision_entry()["items"]
    key = _vision_entry()["template_key"]
    mine = lists.create_checklist(None, name="Soccer Vision", sport="soccer")
    lists.add_item(mine, label="My own check", kind="bool")
    assert lists.library_row(key) is None

    seeded = lists.seed_checklist(tournament, key)

    row = site_rows().get(name="Soccer Vision")
    assert row == mine and row.template_key == key and seeded.source == row
    assert seeded.items.count() == len(original_items) + 1 == row.items.count()
    labels = list(mine.items.order_by("position").values_list("label", flat=True))
    assert labels[0] == "My own check" and len(labels) > 1
    assert len(set(mine.items.values_list("position", flat=True))) == len(labels)
    assert site_rows().filter(name="Soccer Vision").count() == 1
