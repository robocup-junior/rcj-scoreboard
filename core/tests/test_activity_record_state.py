"""The Activity page's Before / After columns: the whole audited record around each entry."""

import csv
import datetime
import io

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.activity import record_states
from core.audit import created_changes, log_change
from core.models import Volunteer, VolunteerAssignment
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    UserFactory,
    VolunteerAssignmentFactory,
    VolunteerFactory,
    VolunteerRoleFactory,
)
from soccer.models import Match, MatchReferee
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


def _strip_record(entry):
    """What an update entry written before the record was stored looks like."""
    data = {k: v for k, v in entry.additional_data.items() if k != "unchanged"}
    LogEntry.objects.filter(pk=entry.pk).update(additional_data=data)
    entry.refresh_from_db()
    return entry


def _values(side):
    return {label: value for label, value, _ in side.rows}


def test_csv_has_before_and_after(host_client, tournament, lifecycle):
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


def _old_style_matches(stage, count):
    for _ in range(count):
        match = MatchFactory(stage=stage, field=FieldFactory(tournament=stage.league.tournament))
        log_change(match, action=CREATE, changes=created_changes(match))
        _strip_record(log_change(match, action=UPDATE, changes={"comment": ["", "x"]}))


def test_query_count_does_not_grow_with_the_rows(host_client, tournament, stage):
    url = reverse("tournament:activity", kwargs={"slug": tournament.slug})
    matches_only = {"what": ContentType.objects.get_for_model(Match).pk}
    _old_style_matches(stage, 3)
    host_client.get(url, matches_only)  # warm the per-process caches
    with CaptureQueriesContext(connection) as few:
        host_client.get(url, matches_only)
    _old_style_matches(stage, 12)
    with CaptureQueriesContext(connection) as many:
        response = host_client.get(url, matches_only)

    # 15 matches, each a create and an update to reconstruct, each on its own field and teams.
    assert len(response.context["rows"]) == 30 + 15  # plus the factories' own creates
    assert len(many) == len(few)


def _league_role_assignments(tournament, count):
    for _ in range(count):
        role = VolunteerRoleFactory(
            tournament=tournament, league=LeagueFactory(tournament=tournament)
        )
        VolunteerAssignmentFactory(volunteer__tournament=tournament, role=role)


def test_query_count_does_not_grow_with_nullable_foreign_keys(host_client, tournament):
    # A volunteer role's name reads its league, a nullable foreign key that a bare
    # select_related() leaves out.
    url = reverse("tournament:activity", kwargs={"slug": tournament.slug})
    assignments_only = {"what": ContentType.objects.get_for_model(VolunteerAssignment).pk}
    _league_role_assignments(tournament, 2)
    host_client.get(url, assignments_only)  # warm the per-process caches
    with CaptureQueriesContext(connection) as few:
        host_client.get(url, assignments_only)
    _league_role_assignments(tournament, 10)
    with CaptureQueriesContext(connection) as many:
        response = host_client.get(url, assignments_only)

    assert len(response.context["rows"]) == 12
    after = {value for _, value, _ in response.context["rows"][0]["after"].rows}
    assert any(value and " Role " in value for value in after)  # "<league abbrev> Role n"
    assert len(many) == len(few)


def test_masked_choices_read_as_redacted_on_the_page_and_in_the_csv(host_client, tournament):
    # gender and country have choices; a masked value is none of them, and must still read
    # as set ("[redacted]"), never as blank, while a cleared one reads as blank.
    volunteer = VolunteerFactory(
        tournament=tournament, notes="Secret allergy", external_id="EXT-9917"
    )
    volunteer.gender, volunteer.country = "male", "DE"
    volunteer.save()
    volunteer.gender = ""
    volunteer.save()
    url = reverse("tournament:activity", kwargs={"slug": tournament.slug})
    volunteers_only = {"what": ContentType.objects.get_for_model(Volunteer).pk}

    response = host_client.get(url, volunteers_only)
    cleared, changed, _created = response.context["rows"]  # newest first
    assert ("gender", "[redacted]", "[redacted]") in changed["changes"]
    assert ("country", "[redacted]", "[redacted]") in changed["changes"]
    assert ("gender", "[redacted]", "—") in cleared["changes"]
    before = {label: value for label, value, _ in changed["before"].rows}
    after = {label: value for label, value, _ in cleared["after"].rows}
    assert before["gender"] == before["country"] == "[redacted]"
    assert after["gender"] == "—" and after["country"] == "[redacted]"
    html = response.content.decode()
    for secret in ("Secret", "Female", "Male", "Slovakia", "Germany", "EXT-9917"):
        assert secret not in html
    assert before["external id"] == "[redacted]"

    body = b"".join(
        host_client.get(
            reverse("tournament:activity_csv", kwargs={"slug": tournament.slug}), volunteers_only
        ).streaming_content
    ).decode()
    assert "gender: [redacted] → [redacted]" in body
    assert "country: [redacted]" in body
    for secret in ("Secret", "Female", "Male", "Slovakia", "Germany", "EXT-9917"):
        assert secret not in body
    assert "external id: [redacted]" in body


def test_a_cleared_membership_reads_its_real_members(tournament):
    first, second = LeagueFactory(tournament=tournament), LeagueFactory(tournament=tournament)
    LeagueFactory(tournament=tournament)  # never a member
    field = FieldFactory(tournament=tournament)
    field.leagues.set([first, second])
    field.leagues.clear()
    _, added, cleared = entries_for(field)
    both = ", ".join(sorted([str(first), str(second)]))
    assert (states(added)[0]["leagues"], states(added)[1]["leagues"]) == ("—", both)
    assert (states(cleared)[0]["leagues"], states(cleared)[1]["leagues"]) == (both, "—")
