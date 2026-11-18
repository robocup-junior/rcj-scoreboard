"""static/js/checklist_editor.js: add, remove and move rows (run with node, against fakes)."""

from pathlib import Path

import pytest

from tests.helpers import run_node


@pytest.fixture(scope="module")
def seen():
    return run_node(Path(__file__).with_name("checklist_editor.cjs"))


def test_add_appends_a_row_with_the_next_index_and_bumps_the_form_count(seen):
    assert seen["add"] == {
        "rows": 4,
        "total": "4",
        "label": "item 3",
        "position": 3,
        "focused": True,
        "nextTotal": "5",
    }


def test_removing_a_saved_row_hides_it_and_ticks_delete(seen):
    assert seen["removeSaved"] == {"hidden": True, "delete": True, "stillThere": 3, "total": "3"}


def test_removing_a_new_row_hides_it_and_keeps_the_indexes_dense(seen):
    assert seen["removeNew"] == {"rows": 4, "total": "4", "hidden": True, "delete": True}


def test_up_and_down_swap_the_rows_and_their_positions(seen):
    assert seen["up"] == {"labels": ["item 1", "item 0", "item 2"], "positions": [0, 1, 2]}
    assert seen["down"] == {"labels": ["item 0", "item 2", "item 1"], "positions": [0, 1, 2]}
    assert seen["lastStays"] == ["item 0", "item 2", "item 1"]


def test_moving_skips_a_removed_row(seen):
    assert seen["skipsHidden"] == ["item 1", "item 2", "item 0"]


def test_the_photo_slot_list_adds_moves_and_removes_like_the_items(seen):
    assert seen["slotAdd"] == {"rows": 4, "total": "4", "position": 3}
    assert seen["slotMove"] == {
        "labels": ["item 0", "item 2", "item 1", "item 3"],
        "positions": [0, 1, 2, 3],
    }
    assert seen["slotRemove"] == {"hidden": True, "delete": True, "total": "4"}


def test_each_list_handles_only_its_own_buttons(seen):
    assert seen["owns"] == {
        "addSlot": True,
        "addItem": False,
        "slotRowButton": True,
        "itemRowButton": False,
    }
