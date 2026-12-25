"""Score confirmations retain earlier choices and the selected conflict clock."""

from datetime import datetime

import pytest
from auditlog.models import LogEntry

from soccer.models import Match
from soccer.tests.audit_helpers import log_entries
from soccer.tests.match_edit_view_helpers import _post, _write_elsewhere
from tests.facets import scenario
from tests.helpers import tags

pytestmark = pytest.mark.django_db


def _confirms(response):
    """The warnings of the form: is the box of each ticked?"""
    boxes = [box for box in tags(response, "input") if box.get("name") == "confirm"]
    return {box["value"]: "checked" in box for box in boxes}


def _hidden(response):
    inputs = tags(response, "input")
    return {i.get("name"): i.get("value", "") for i in inputs if i.get("type") == "hidden"}


def facet_successive_warning_confirmation_retains_checked_codes(scorer_client, match):
    score = {"home_goals": "13", "away_goals": "3", "home_points": "1", "away_points": "1"}
    first = _post(scorer_client, match, **score)
    assert first.status_code == 200
    assert set(_confirms(first)) == {"points_mismatch", "at_cap"}
    second = _post(scorer_client, match, **score, confirm=["points_mismatch"])
    assert second.status_code == 200
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED
    confirms = _confirms(second)
    retained = [code for code, checked in confirms.items() if checked]
    third = _post(scorer_client, match, **score, confirm=[*retained, "at_cap"])
    assert third.status_code == 302
    assert confirms == {"points_mismatch": True, "at_cap": False}
    match.refresh_from_db()
    assert (match.home_goals, match.away_goals, match.home_points, match.away_points) == (
        13,
        3,
        1,
        1,
    )
    entry = log_entries(match, LogEntry.Action.UPDATE).last()
    assert set(entry.additional_data["confirmed_warnings"]) == {"points_mismatch", "at_cap"}


@pytest.mark.parametrize("selected_time", ["2026-11-03T12:05:09+00:00", ""])
def facet_keep_mine_clock_survives_the_score_warning_form(
    scorer_client, scorer, match, selected_time
):
    _write_elsewhere(match, scorer)
    score = {"home_goals": "13", "away_goals": "3"}
    stale = _post(scorer_client, match, **score, device_submitted_at=selected_time)
    assert stale.status_code == 409
    lost_clock = _hidden(stale)["my_device_submitted_at"]
    match.refresh_from_db()
    warning = _post(
        scorer_client,
        match,
        **score,
        resolution="keep_mine",
        my_device_submitted_at=lost_clock,
        device_submitted_at="2026-11-03T12:09:00+00:00",
    )
    assert warning.status_code == 200 and "at_cap" in _confirms(warning)
    hidden = _hidden(warning)
    saved = _post(
        scorer_client,
        match,
        **score,
        resolution=hidden.get("resolution", "manual"),
        my_device_submitted_at=hidden.get("my_device_submitted_at", ""),
        device_submitted_at="2026-11-03T12:12:00+00:00",
        confirm=["at_cap"],
    )
    assert saved.status_code == 302
    match.refresh_from_db()
    expected = datetime.fromisoformat(selected_time) if selected_time else None
    assert match.device_submitted_at == expected
    assert hidden["resolution"] == "keep_mine" and hidden["my_device_submitted_at"] == lost_clock
    assert match.status == Match.Status.COMPLETED
    entry = log_entries(match, LogEntry.Action.UPDATE).last()
    if expected:
        # auditlog serializes aware DateTimeFields as naive UTC.
        assert datetime.fromisoformat(
            entry.changes_dict["device_submitted_at"][1]
        ) == expected.replace(tzinfo=None)


test_match_warning_flow = scenario("scorer_client", "scorer", "match")
