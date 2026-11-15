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


def test_the_page_is_one_form_with_one_save_bar(host_client, edit, checklist):
    page = host_client.get(edit).content.decode()
    assert page.count('<button type="submit" class="btn btn-primary">Save</button>') == 1
    assert page.count('name="items-0-label"') == 1 and "items-TOTAL_FORMS" in page
    assert 'name="action" value="update_item"' not in page
    assert ">Cancel</a>" in page and "All checklists" not in page


def test_saving_without_changes_keeps_the_version(host_client, edit, checklist):
    version = checklist.current_version()
    before = keys(checklist)
    response = host_client.post(edit, editor_data(checklist))
    assert response.status_code == 302
    assert keys(checklist) == before
    assert checklist.current_version() == version


def test_one_save_edits_adds_reorders_and_removes(host_client, edit, checklist):
    InspectionFactory(checklist_version=checklist.current_version())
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


def test_recorded_inspections_keep_their_version(host_client, edit, checklist):
    old = checklist.current_version()
    record = InspectionFactory(checklist_version=old)
    host_client.post(edit, editor_data(checklist, add=[{"label": "Extra", "kind": "bool"}]))
    record.refresh_from_db()
    assert record.checklist_version == old
    assert checklist.current_version().number == old.number + 1
    assert all(row["label"] != "Extra" for row in old.items)


def test_a_bad_row_shows_its_error_and_keeps_every_input(host_client, edit, checklist):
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


def test_an_untouched_new_row_is_ignored(host_client, edit, checklist):
    count = checklist.items.count()
    host_client.post(edit, editor_data(checklist, add=[{}]))
    assert checklist.items.count() == count


def test_a_taken_name_is_refused_on_the_name_field(host_client, tournament, edit, checklist):
    seed_checklist(tournament, "vision", "Taken")
    response = host_client.post(edit, editor_data(checklist, name="taken"))
    assert response.status_code == 400
    assert "already has a checklist called taken" in response.content.decode()


def test_an_item_of_another_checklist_is_refused(host_client, tournament, edit, checklist):
    other = seed_checklist(tournament, "vision", "Other")
    data = editor_data(checklist)
    data["items-0-pk"] = other.items.first().pk
    assert host_client.post(edit, data).status_code == 400
    assert other.items.first().label == other.items.first().label


def test_a_removed_row_that_is_gone_does_not_block_the_save(host_client, edit, checklist):
    data = editor_data(checklist)
    data["items-0-pk"] = 999999
    data["items-0-DELETE"] = "on"
    assert host_client.post(edit, data).status_code == 302


def test_a_row_that_is_gone_is_a_visible_form_level_error(host_client, edit, checklist):
    data = editor_data(checklist)
    data["items-0-pk"] = 999999
    response = host_client.post(edit, data)
    assert response.status_code == 400
    assert "changed or deleted by someone else" in response.content.decode()


def test_an_untouched_save_updates_no_item_rows(host_client, edit, checklist, monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("an item was updated")

    monkeypatch.setattr("inspection.editor.update_item", refuse)
    assert host_client.post(edit, editor_data(checklist)).status_code == 302
