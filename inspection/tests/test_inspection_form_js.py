"""static/js/inspection_form.js: limit check, result prefill and the upload wait (run with node)."""

from pathlib import Path

import pytest

from tests.helpers import run_node


@pytest.fixture(scope="module")
def seen():
    return run_node(Path(__file__).with_name("inspection_form.cjs"))


def test_limit_check_shows_the_limit_and_flags_a_value_over_it(seen):
    limit = seen["limit"]
    assert limit["under"] == {"text": "≤ 1100 g", "exceeded": False}
    assert limit["atLimit"]["exceeded"] is False
    assert limit["over"]["exceeded"] is True
    assert limit["comma"]["exceeded"] is True  # a decimal comma is read as a point
    assert limit["empty"]["exceeded"] is False
    assert limit["noUnit"]["text"] == "≤ 12.5"


def test_an_item_passes_fails_or_is_unanswered(seen):
    got = seen["itemPass"]
    assert [got["numberUnder"], got["numberOver"], got["numberEmpty"], got["numberNoLimit"]] == [
        True,
        False,
        None,
        True,
    ]
    assert [got["boolPass"], got["boolFail"], got["boolNone"]] == [True, False, None]
    assert [got["choicePass"], got["choiceFail"], got["choiceNone"]] == [True, False, None]


def test_a_battery_passes_by_nominal_cells_or_measured_voltage(seen):
    got = seen["itemPass"]
    assert got["batteryNominal"] is True
    assert got["batteryCells"] is True  # 3 x 3.7 V = 11.1 V
    assert got["batteryTooManyCells"] is False  # 4 x 3.7 V = 14.8 V is over 12 V
    assert got["batteryCellsAtLimit"] is True  # 3 x 3.7 V is 11.1 V, as the server counts it
    assert got["batteryMeasuredFull"] is True  # 3 cells at full charge: 12.6 V
    assert got["batteryMeasuredOver"] is False
    assert got["batteryTolerance"] is True
    assert got["batteryNothing"] is None
    # Without a limit any voltage passes, as on the server, which wants a tolerance with a
    # measured one.
    assert got["batteryNoLimit"] == [True, True, True, None, None]


def test_the_result_is_prefilled_from_the_items(seen):
    assert seen["suggest"] == {
        "allPass": "pass",
        "anyFail": "fail",
        "overLimit": "fail",
        "unanswered": "",
        "none": "",
    }
    assert seen["next"] == {
        "prefills": "pass",
        "keepsChosen": "conditional",
        "noSuggestionLeaves": "fail",
        "followsTheItems": "fail",
    }


def test_save_waits_until_the_last_upload_has_ended(seen):
    assert seen["uploads"] == [False, True, True, False, 0]


def test_a_photo_alone_counts_as_a_change(seen):
    assert seen["changes"] == [False, True, False, True]
