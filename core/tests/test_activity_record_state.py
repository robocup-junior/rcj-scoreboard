"""The Activity page's Before / After columns: the whole audited record around each entry."""

import csv
import datetime
import io

import pytest
from auditlog.models import LogEntry
from django.urls import reverse
from django.utils import dateformat

from core.activity.record_states import UNKNOWN, record_states
from core.tests.factories import (
    FieldFactory,
    UserFactory,
)
from soccer.models import MatchReferee
from soccer.services.match_writes import commit_match_result_cas, completion_payload
from soccer.tests.factories import MatchFactory
from soccer.tests.scheduling_helpers import at, eligible_referee

pytestmark = pytest.mark.django_db

CREATE, UPDATE, DELETE = LogEntry.Action.CREATE, LogEntry.Action.UPDATE, LogEntry.Action.DELETE


@pytest.fixture(autouse=True)
def utc(tournament):
    tournament.timezone = "UTC"
    tournament.save(update_fields=["timezone"])


def states(entry):
    """``(before, after)`` as ``{label: value}`` (``None`` for an unknown value), the set of
    labels marked changed, and whether each side is reconstructed."""
    before, after = record_states([entry], {}, tz=datetime.UTC)[entry.pk]

    def values(side):
        return None if side is None else {label: value for label, value, _ in side.rows}

    side = after or before
    changed = {label for label, _, is_changed in side.rows if is_changed}
    rebuilt = tuple(s.reconstructed if s else None for s in (before, after))
    return values(before), values(after), changed, rebuilt


def entries_for(obj):
    return list(LogEntry.objects.get_for_object(obj).order_by("timestamp", "pk"))


@pytest.fixture
def lifecycle(tournament, league, stage):
    """A Match created, scheduled on a field, its referee swapped, then given a result."""
    field = FieldFactory(tournament=tournament, name="Field 3")
    match = MatchFactory(stage=stage)
    match.scheduled_start = at(tournament, 9)
    match.field = field
    match.save()
    first, second = eligible_referee(league), eligible_referee(league)
    assignment = MatchReferee.objects.create(match=match, referee=first, role="main")
    assignment.referee = second
    assignment.save()
    match.refresh_from_db()
    commit_match_result_cas(
        match=match,
        payload=completion_payload(match, 2, 1, "", UserFactory()),
        submitted_version=match.version,
        actor=UserFactory(),
    )
    return match, assignment, first, second


def _match_lifecycle_before_and_after(lifecycle):
    match, assignment, first, second = lifecycle
    created, scheduled, result = entries_for(match)
    home, away = str(match.home_team), str(match.away_team)

    before, after, _, rebuilt = states(created)
    assert before is None
    assert after["home team"] == home and after["field"] == "—" and after["status"] == "Scheduled"
    assert rebuilt == (None, False)

    before, after, changed, rebuilt = states(scheduled)
    assert changed == {"scheduled start", "field"}
    assert (before["field"], after["field"]) == ("—", "Field 3")
    start = dateformat.format(match.scheduled_start, "D j M H:i T")
    assert (before["scheduled start"], after["scheduled start"]) == ("—", start)
    assert before["home team"] == after["home team"] == home
    assert before["status"] == after["status"] == "Scheduled"
    assert rebuilt == (False, False)

    # The result is written with update() and logged by hand (log_change).
    before, after, changed, rebuilt = states(result)
    assert {"status", "home goals", "away goals"} <= changed
    assert (before["status"], after["status"]) == ("Scheduled", "Completed")
    assert (before["home goals"], after["home goals"]) == ("—", "2")
    assert before["field"] == after["field"] == "Field 3"
    assert before["away team"] == after["away team"] == away
    assert rebuilt == (False, False)

    _, swap = entries_for(assignment)
    before, after, changed, rebuilt = states(swap)
    assert changed == {"referee"}
    assert (before["referee"], after["referee"]) == (str(first), str(second))
    assert before["match"] == after["match"] == str(match)
    assert rebuilt == (False, False)


def _strip_record(entry):
    """What an update entry written before the record was stored looks like."""
    data = {k: v for k, v in entry.additional_data.items() if k != "unchanged"}
    LogEntry.objects.filter(pk=entry.pk).update(additional_data=data)
    entry.refresh_from_db()
    return entry


def _older_update_is_reconstructed_from_the_other_entries(lifecycle):
    match = lifecycle[0]
    _, scheduled, result = (_strip_record(e) for e in entries_for(match))

    before, after, changed, rebuilt = states(scheduled)
    assert rebuilt == (True, True)
    assert changed == {"scheduled start", "field"}
    assert (before["field"], after["field"]) == ("—", "Field 3")
    assert before["home team"] == after["home team"] == str(match.home_team)
    assert UNKNOWN not in before.values()

    before, after, _, rebuilt = states(result)
    assert rebuilt == (True, True)
    assert before["field"] == after["field"] == "Field 3"
    assert (before["status"], after["status"]) == ("Scheduled", "Completed")


LEGACY = {"version": [2, 3], "referees": [{}, {"1": "main"}]}


def _csv_has_before_and_after(host_client, tournament, lifecycle):
    match = lifecycle[0]
    response = host_client.get(
        reverse("tournament:activity_csv", kwargs={"slug": tournament.slug}),
        {"what": LogEntry.objects.get_for_object(match).first().content_type_id},
    )
    rows = list(csv.reader(io.StringIO(b"".join(response.streaming_content).decode())))

    header, result, scheduled, created = rows
    before, after = header.index("before"), header.index("after")
    assert after == before + 1
    assert created[before] == "" and "home team: " in created[after]
    assert "field: —" in scheduled[before] and "field: Field 3" in scheduled[after]
    assert "status: Scheduled" in result[before] and "status: Completed" in result[after]


def test_the_match_lifecycle_reads_before_and_after_on_the_page_and_in_the_csv(
    host_client, tournament, lifecycle
):
    _match_lifecycle_before_and_after(lifecycle)
    _csv_has_before_and_after(host_client, tournament, lifecycle)
    _older_update_is_reconstructed_from_the_other_entries(lifecycle)
