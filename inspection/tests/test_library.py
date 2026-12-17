"""The site checklist library: loading the RCJ templates, who may edit them, and tournament copies."""

import pytest
from django.urls import reverse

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
@pytest.mark.parametrize("key", SOCCER)
def test_every_soccer_default_cites_its_rule_and_ships_pending_review(key):
    items = bundled_items(key)
    assert [i["key"] for i in items if not (i["rule"] and i["pending_review"])] == []


# IN-028: the communication module is a 2v2 item (Soccer rules 3.2, 7.1); Entry is 1v1.
@pytest.mark.parametrize("key", SOCCER)
def test_only_the_2v2_leagues_ask_for_the_communication_module(key):
    keys = {item["key"] for item in bundled_items(key)}
    two_v_two = not key.startswith("entry")
    assert ("comm_module" in keys, "not_22_robot" in keys) == (two_v_two, not two_v_two)


def test_the_pending_review_mark_follows_the_library_into_copies_and_their_editor(
    host_client, tournament, monkeypatch
):
    import_bundled()
    row = site_rows().get(template_key="vision")
    [copy] = copy_to_tournament([row], tournament)
    edit = reverse("inspection:checklist_edit", kwargs={"slug": tournament.slug, "pk": copy.pk})
    page = host_client.get(edit).content.decode()
    assert page.count("data-pending-review") == row.items.count()
    # The defaults were reviewed: the next bundled file ships without the mark.
    reviewed = [
        {**t, "items": [{**i, "pending_review": False} for i in t["items"]]} for t in bundled()
    ]
    monkeypatch.setattr("inspection.library.bundled", lambda: reviewed)
    import_bundled()
    update_from_library(copy)
    assert "data-pending-review" not in host_client.get(edit).content.decode()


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


def test_a_library_template_cannot_take_another_ones_name(admin_client):
    import_bundled()
    row = site_rows().get(name="Rescue Line")
    edit = reverse("inspection:library_edit", kwargs={"pk": row.pk})
    assert admin_client.post(edit, editor_data(row, name="Rescue Maze")).status_code == 400
    row.refresh_from_db()
    assert row.name == "Rescue Line"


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


def _delete_url(row):
    return reverse("inspection:library_delete", kwargs={"pk": row.pk})


def test_deleting_a_library_checklist_leaves_tournament_copies_working(admin_client, tournament):
    import_bundled()
    row = site_rows().get(name="Rescue Maze")
    [copy] = copy_to_tournament([row], tournament)
    items = [i.as_dict() for i in copy.items.all()]

    response = admin_client.post(_delete_url(row))

    assert response.status_code == 302 and response.url == LIBRARY
    assert not ChecklistTemplate.objects.filter(pk=row.pk).exists()
    assert not ChecklistItem.objects.filter(checklist_id=row.pk).exists()
    copy.refresh_from_db()
    assert copy.source_id is None and not copy.archived
    assert [i.as_dict() for i in copy.items.all()] == items


def test_only_a_site_admin_deletes_a_library_checklist(client, host_client):
    import_bundled()
    row = site_rows().first()
    assert host_client.post(_delete_url(row)).status_code == 403
    client.logout()
    assert client.post(_delete_url(row)).status_code == 302
    assert ChecklistTemplate.objects.filter(pk=row.pk).exists()


def test_delete_never_reaches_a_tournament_checklist_and_is_post_only(admin_client, tournament):
    import_bundled()
    [mine] = copy_to_tournament([site_rows().first()], tournament)
    assert admin_client.post(_delete_url(mine)).status_code == 404
    assert admin_client.get(_delete_url(mine)).status_code == 405
    assert ChecklistTemplate.objects.filter(pk=mine.pk).exists()


def test_the_library_page_offers_a_confirmed_delete_on_every_row(admin_client):
    import_bundled()
    row = site_rows().first()
    html = admin_client.get(LIBRARY).content.decode()
    form = html.split(f'action="{_delete_url(row)}"')[1].split("</form>")[0]
    assert "data-confirm=" in form and "csrfmiddlewaretoken" in form
    assert html.count("data-confirm-danger") == site_rows().count()


def _vision_entry():
    return next(t for t in bundled() if t["name"] == "Soccer Vision")


def _soccer_vision():
    return site_rows().get(name="Soccer Vision")


def test_a_library_copy_has_no_rulebook_category(admin_client, tournament):
    import_bundled()
    original = _soccer_vision()
    key = original.template_key
    admin_client.post(reverse("inspection:library_copy", kwargs={"pk": original.pk}))
    copy = site_rows().get(name="Copy of Soccer Vision")
    assert copy.template_key == "" and copy.items.count() == original.items.count()
    assert lists.library_row(key) == original
    assert lists.seed_checklist(tournament, key).source == original


def test_with_the_original_deleted_the_category_is_rebuilt_from_the_bundle(
    admin_client, tournament
):
    import_bundled()
    original = _soccer_vision()
    key = original.template_key
    admin_client.post(reverse("inspection:library_copy", kwargs={"pk": original.pk}))
    copy = site_rows().get(name="Copy of Soccer Vision")
    admin_client.post(reverse("inspection:library_delete", kwargs={"pk": original.pk}))
    assert lists.library_row(key) is None

    seeded = lists.seed_checklist(tournament, key)

    restored = site_rows().get(name="Soccer Vision")
    assert restored.template_key == key and seeded.source == restored
    assert lists.library_row(key) == restored
    assert copy.template_key == "" and site_rows().filter(pk=copy.pk).exists()


def test_a_deleted_rulebook_row_comes_back_alone_and_edited_rows_keep_their_edits(
    admin_client, tournament
):
    import_bundled()
    original = _soccer_vision()
    key = original.template_key
    others_before = set(site_rows().exclude(template_key=key).values_list("pk", flat=True))
    edited = site_rows().exclude(template_key=key).first()
    item = edited.items.first()
    item.label = "An admin's own wording"
    item.save()
    for row in site_rows().filter(template_key=key):
        admin_client.post(reverse("inspection:library_delete", kwargs={"pk": row.pk}))
    assert lists.library_row(key) is None
    before = ChecklistTemplate.objects.count()

    seeded = lists.seed_checklist(tournament, key)

    assert seeded.source is not None and seeded.source.template_key == key
    assert site_rows().filter(template_key=key).exists()
    item.refresh_from_db()
    assert item.label == "An admin's own wording"
    assert set(site_rows().exclude(template_key=key).values_list("pk", flat=True)) == others_before
    assert (
        ChecklistTemplate.objects.count()
        == before + len([t for t in bundled() if t["template_key"] == key]) + 1
    )


def test_a_hand_made_row_with_a_bundled_name_does_not_leave_the_category_empty(tournament):
    original_items = _vision_entry()["items"]
    key = _vision_entry()["template_key"]
    lists.create_checklist(None, name="Soccer Vision", sport="soccer")
    assert lists.library_row(key) is None

    seeded = lists.seed_checklist(tournament, key)

    row = site_rows().get(name="Soccer Vision")
    assert row.template_key == key and seeded.source == row
    assert seeded.items.count() == len(original_items) == row.items.count()
    assert site_rows().filter(name="Soccer Vision").count() == 1


def test_taking_over_a_hand_made_row_keeps_its_own_items(tournament):
    key = _vision_entry()["template_key"]
    mine = lists.create_checklist(None, name="Soccer Vision", sport="soccer")
    lists.add_item(mine, label="My own check", kind="bool")
    lists.ensure_library_row(key)
    mine.refresh_from_db()
    labels = list(mine.items.order_by("position").values_list("label", flat=True))
    assert labels[0] == "My own check" and len(labels) > 1
    assert len(set(mine.items.values_list("position", flat=True))) == len(labels)


def test_the_rulebook_checks_survive_deleting_every_row_of_the_category(admin_client):
    import_bundled()
    original = _soccer_vision()
    key = original.template_key
    expected = lists.rulebook_criteria(key)
    assert expected
    for row in site_rows().filter(template_key=key):
        admin_client.post(reverse("inspection:library_delete", kwargs={"pk": row.pk}))
    count = ChecklistTemplate.objects.count()
    assert lists.rulebook_criteria(key) == expected
    assert ChecklistTemplate.objects.count() == count
