"""The checklist editor: one form, one Save; versions move on only when the content did."""

import pytest
from django.urls import reverse

from inspection.checklists import seed_checklist
from inspection.tests.editor import editor_data
from inspection.tests.factories import InspectionFactory

pytestmark = pytest.mark.django_db


@pytest.fixture
def checklist(tournament):
    return seed_checklist(tournament, "infrared", "Editable")


@pytest.fixture
def edit(tournament, checklist):
    return reverse(
        "inspection:checklist_edit", kwargs={"slug": tournament.slug, "pk": checklist.pk}
    )


def keys(checklist):
    return list(checklist.items.values_list("key", flat=True))


def slots(checklist):
    return [(s["key"], s["label"], s["required"]) for s in checklist.photo_slots]


def test_the_editor_refuses_bad_input_and_one_save_edits_adds_reorders_and_removes(
    host_client, tournament, edit, checklist
):
    """Slow on purpose: one checklist and login serve every refusal, then the one save that
    works, so the checklist moves from one state to the next."""
    # A bad row shows its error and keeps every input.
    data = editor_data(
        checklist,
        name="Kept name",
        edits={keys(checklist)[0]: {"label": ""}},
        add=[{"label": "Typed but unsaved", "limit": "heavy", "kind": "number"}],
    )
    response = host_client.post(edit, data)
    page = response.content.decode()
    assert response.status_code == 400
    assert "Enter the text of the item." in page and "A limit is a number." in page
    assert "Kept name" in page and "Typed but unsaved" in page
    checklist.refresh_from_db()
    assert checklist.name == "Editable"

    # An untouched new row is ignored.
    count = checklist.items.count()
    host_client.post(edit, editor_data(checklist, add=[{}]))
    assert checklist.items.count() == count

    # A taken name is refused on the name field.
    seed_checklist(tournament, "vision", "Taken")
    response = host_client.post(edit, editor_data(checklist, name="taken"))
    assert response.status_code == 400
    assert "already has a checklist called taken" in response.content.decode()

    # An item of another checklist is refused.
    target = seed_checklist(tournament, "vision", "Other").items.first()
    data = editor_data(checklist, edits={keys(checklist)[0]: {"label": "Hijacked"}})
    data["items-0-pk"] = target.pk
    assert host_client.post(edit, data).status_code == 400
    target.refresh_from_db()
    assert target.label != "Hijacked"

    # A row that is gone: removing it does not block the save, editing it is a visible error.
    data = editor_data(checklist)
    data["items-0-pk"] = 999999
    response = host_client.post(edit, data)
    assert response.status_code == 400
    assert "changed or deleted by someone else" in response.content.decode()
    data["items-0-DELETE"] = "on"
    assert host_client.post(edit, data).status_code == 302

    # Non-ASCII digits in the row fields never 500.
    data = editor_data(checklist)
    data["items-0-pk"] = "²"
    data["items-0-position"] = "²"
    assert host_client.post(edit, data).status_code == 400
    data = editor_data(checklist)
    data["items-0-position"] = "²"
    assert host_client.post(edit, data).status_code < 500

    # An old checklist save keeps the new item edit and the unsaved draft.
    data = editor_data(checklist, name="Draft")
    data["token"] = host_client.get(edit).context["editor"].token
    item = checklist.items.first()
    item.label = "Height with antenna"
    item.save()
    response = host_client.post(edit, data)
    assert response.status_code == 409
    assert response.context["editor"].name == "Draft"
    assert response.context["editor"].token == data["token"]
    item.refresh_from_db()
    checklist.refresh_from_db()
    assert item.label == "Height with antenna"
    assert checklist.name == "Editable"

    # One save edits, adds, reorders and removes; a recorded inspection keeps its version.
    old = checklist.current_version()
    record = InspectionFactory(checklist_version=old)
    first, second, last = keys(checklist)[0], keys(checklist)[1], keys(checklist)[-1]
    order = keys(checklist)
    order[0], order[1] = order[1], order[0]
    response = host_client.post(
        edit,
        editor_data(
            checklist,
            name="Renamed",
            edits={first: {"label": "Changed label"}},
            add=[{"label": "A new check", "kind": "bool"}],
            remove=[last],
            order=order,
        ),
    )
    assert response.status_code == 302
    checklist.refresh_from_db()
    assert checklist.name == "Renamed"
    now = keys(checklist)
    assert now[0] == second and now[1] == first and last not in now
    assert checklist.items.get(key=first).label == "Changed label"
    assert checklist.items.filter(label="A new check").exists()
    assert [i.position for i in checklist.items.all()] == list(range(len(now)))
    record.refresh_from_db()
    assert record.checklist_version == old
    assert checklist.current_version().number == old.number + 1
    assert all(row["label"] != "A new check" for row in old.items)


def test_the_editor_saves_photo_slots_and_the_version_moves_only_with_content(
    host_client, edit, checklist
):
    """Slow on purpose: one checklist and login take every slot edit in turn."""
    old = checklist.current_version()
    record = InspectionFactory(checklist_version=old)
    assert slots(checklist) == [
        ("top", "Top", True),
        ("front", "Front", True),
        ("bottom", "Bottom", True),
    ]
    # Saving as it is, or only renaming the checklist, is no new content.
    assert host_client.post(edit, editor_data(checklist)).status_code == 302
    assert host_client.post(edit, editor_data(checklist, name="Renamed")).status_code == 302
    checklist.refresh_from_db()
    assert checklist.name == "Renamed"
    assert checklist.current_version() == old
    # A slot change is content: the version moves on and the recorded one keeps its slots.
    host_client.post(edit, editor_data(checklist, slot_remove=["bottom"]))
    record.refresh_from_db()
    assert [s["key"] for s in record.checklist_version.photo_slots] == ["top", "front", "bottom"]
    checklist.refresh_from_db()
    now = checklist.current_version()
    assert now.number == old.number + 1
    assert [s["key"] for s in now.photo_slots] == ["top", "front"]
    host_client.post(edit, editor_data(checklist, team_photo=False))
    checklist.refresh_from_db()
    assert checklist.current_version().number == now.number + 1  # the team photo is content too
    assert checklist.team_photo is False
    # So is an item's limit; reading the version again makes no new one.
    weight = checklist.items.get(key="weight_g")
    weight.limit = 1400.0
    weight.save()
    latest = checklist.current_version()
    assert latest.number == now.number + 2 and checklist.current_version() == latest

    # One save adds, renames, reorders and removes slots.
    response = host_client.post(
        edit,
        editor_data(
            checklist,
            slot_edits={"front": {"label": "Front view", "required": False}},
            slot_remove=["top"],
            slot_add=[{"label": "Left side", "required": True}],
            slot_order=["front", "top"],
        ),
    )
    assert response.status_code == 302
    checklist.refresh_from_db()
    # A renamed slot keeps its key (its photos stay); a new one gets a key from its name.
    assert slots(checklist) == [("front", "Front view", False), ("left-side", "Left side", True)]

    # A slot added again after removing it gets its old key back.
    host_client.post(
        edit, editor_data(checklist, slot_remove=["front"], slot_add=[{"label": "Front"}])
    )
    checklist.refresh_from_db()
    assert slots(checklist) == [("left-side", "Left side", True), ("front", "Front", False)]

    # Two slots cannot share a name, and "other" is reserved.
    response = host_client.post(edit, editor_data(checklist, slot_add=[{"label": "front"}]))
    assert (
        response.status_code == 400 and "Another photo has this name." in response.content.decode()
    )
    response = host_client.post(edit, editor_data(checklist, slot_add=[{"label": "Other"}]))
    assert response.status_code == 400 and "choose another name" in response.content.decode()
    response = host_client.post(
        edit, editor_data(checklist, slot_edits={"left-side": {"label": ""}})
    )
    assert (
        response.status_code == 400 and "Enter the name of the photo." in response.content.decode()
    )
    checklist.refresh_from_db()
    assert slots(checklist)[0] == ("left-side", "Left side", True)

    # A slot key the checklist does not have makes a new slot.
    data = editor_data(checklist)
    data["slots-0-key"] = "someone-elses"
    host_client.post(edit, data)
    checklist.refresh_from_db()
    assert [s["key"] for s in checklist.photo_slots] == ["left-side", "front"]
    data["slots-0-key"] = "front"  # twice: the second use is a new slot
    host_client.post(edit, data)
    checklist.refresh_from_db()
    assert [s["key"] for s in checklist.photo_slots] == ["front", "front-2"]
