"""Score confirmations retain earlier choices and the selected conflict clock."""

from datetime import datetime
from html.parser import HTMLParser

import pytest
from auditlog.models import LogEntry

from soccer.models import Match
from soccer.tests.calendar_moves_helpers import Group, run_variants
from soccer.tests.factories import MatchFactory
from soccer.tests.match_edit_view_helpers import _post, _write_elsewhere

pytestmark = pytest.mark.django_db


class Inputs(HTMLParser):
    def __init__(self, response):
        super().__init__()
        self.hidden, self.confirm = {}, {}
        self.feed(response.content.decode())

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag != "input":
            return
        if attrs.get("type") == "hidden":
            self.hidden[attrs.get("name")] = attrs.get("value", "")
        if attrs.get("name") == "confirm":
            self.confirm[attrs["value"]] = "checked" in attrs


def match(stage):
    return MatchFactory(stage=stage)


def _successive_warning_confirmation_retains_checked_codes(scorer_client, match):
    score = {"home_goals": "13", "away_goals": "3", "home_points": "1", "away_points": "1"}
    first = _post(scorer_client, match, **score)
    assert first.status_code == 200
    assert set(Inputs(first).confirm) == {"points_mismatch", "at_cap"}
    second = _post(scorer_client, match, **score, confirm=["points_mismatch"])
    assert second.status_code == 200
    match.refresh_from_db()
    assert match.status == Match.Status.SCHEDULED
    inputs = Inputs(second)
    retained = [code for code, checked in inputs.confirm.items() if checked]
    third = _post(scorer_client, match, **score, confirm=[*retained, "at_cap"])
    assert third.status_code == 302
    assert inputs.confirm == {"points_mismatch": True, "at_cap": False}
    match.refresh_from_db()
    assert (match.home_goals, match.away_goals, match.home_points, match.away_points) == (
        13,
        3,
        1,
        1,
    )
    entry = LogEntry.objects.filter(
        content_type__model="match", object_pk=str(match.pk), action=LogEntry.Action.UPDATE
    ).latest("pk")
    assert set(entry.additional_data["confirmed_warnings"]) == {"points_mismatch", "at_cap"}


def _keep_mine_clock_survives_the_score_warning_form(scorer_client, scorer, match, selected_time):
    _write_elsewhere(match, scorer)
    score = {"home_goals": "13", "away_goals": "3"}
    stale = _post(scorer_client, match, **score, device_submitted_at=selected_time)
    assert stale.status_code == 409
    lost_clock = Inputs(stale).hidden["my_device_submitted_at"]
    match.refresh_from_db()
    warning = _post(
        scorer_client,
        match,
        **score,
        resolution="keep_mine",
        my_device_submitted_at=lost_clock,
        device_submitted_at="2026-11-03T12:09:00+00:00",
    )
    assert warning.status_code == 200 and "at_cap" in Inputs(warning).confirm
    hidden = Inputs(warning).hidden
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
    entry = LogEntry.objects.filter(
        content_type__model="match", object_pk=str(match.pk), action=LogEntry.Action.UPDATE
    ).latest("pk")
    if expected:
        # auditlog serializes aware DateTimeFields as naive UTC.
        assert datetime.fromisoformat(
            entry.changes_dict["device_submitted_at"][1]
        ) == expected.replace(tzinfo=None)


def test_match_warning_flow(scorer_client, scorer, stage):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            Group(
                "match",
                [
                    _successive_warning_confirmation_retains_checked_codes,
                    (
                        _keep_mine_clock_survives_the_score_warning_form,
                        {"selected_time": "2026-11-03T12:05:09+00:00"},
                    ),
                    (_keep_mine_clock_survives_the_score_warning_form, {"selected_time": ""}),
                ],
            ),
        ],
        scorer_client=scorer_client,
        scorer=scorer,
        stage=stage,
        lazy={"match": match},
    )
