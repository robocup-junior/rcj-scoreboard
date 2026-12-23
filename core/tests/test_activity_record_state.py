"""The Activity page's Before / After columns: the whole audited record around each entry."""

import csv
import datetime
import io
import json

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import dateformat

from core.activity.audit import LINKS_EXACT, created_changes, log_change
from core.activity.record_states import UNKNOWN, record_states
from core.models import League, Person, RoleAssignment
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    PersonFactory,
    RoleAssignmentFactory,
    RoleFactory,
    UserFactory,
    VolunteerEventFactory,
)
from soccer.models import Match, MatchReferee
from soccer.services.match_writes import commit_match_result_cas, completion_payload
from soccer.tests.factories import MatchFactory, RefereeFactory
from soccer.tests.scheduling_helpers import at, eligible_referee
from tests.audit_guard import unlogged_writes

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


def _delete_shows_only_before(tournament):
    referee = RefereeFactory(tournament=tournament, experience_level=3)
    referee.delete()
    deleted = LogEntry.objects.get(action=DELETE, content_type__model="referee")

    before, after, _, _ = states(deleted)
    assert after is None
    assert before["experience level"] == "3"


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


def _fields_on_which_the_log_and_the_row_disagree_are_unknown(stage):
    match = MatchFactory(stage=stage, comment="a")  # its create entry says "a"
    entry = _strip_record(log_change(match, action=UPDATE, changes={"home_goals": ["None", "1"]}))
    with unlogged_writes("the gap under test"):
        Match.objects.filter(pk=match.pk).update(comment="b")

    before, after, _, rebuilt = states(entry)
    assert rebuilt == (True, True)
    assert (before["home goals"], after["home goals"]) == ("—", "1")
    assert before["home team"] == after["home team"] == str(match.home_team)  # both agree
    assert before["comment"] is None and after["comment"] is None  # "a" forward, "b" back


def _unknown_when_nothing_else_is_logged_and_the_row_is_gone(stage):
    match = MatchFactory(stage=stage)
    entry = _strip_record(log_change(match, action=UPDATE, changes={"home_goals": ["None", "1"]}))
    match.delete()
    LogEntry.objects.exclude(pk=entry.pk).delete()

    before, after, _, rebuilt = states(entry)
    assert rebuilt == (True, True)
    assert (before["home goals"], after["home goals"]) == ("—", "1")
    assert after["home team"] is None and after["status"] is None


def _masked_fields_stay_masked(tournament):
    person = RefereeFactory(tournament=tournament, person__notes="lives at 1 Secret Road").person
    person.first_name = "Renamed"
    person.save()
    entry = LogEntry.objects.get_for_object(person).get(action=UPDATE)

    assert "Secret" not in json.dumps(entry.additional_data)
    before, after, _, _ = states(entry)
    assert before["notes"] == after["notes"] == "[redacted]"
    # A reconstructed record reads the current row through the same mask.
    _strip_record(entry)
    LogEntry.objects.get_for_object(person).filter(action=CREATE).delete()
    before, after, _, rebuilt = states(entry)
    assert rebuilt == (True, True)
    assert after["notes"] == "[redacted]"


LEGACY = {"version": [2, 3], "referees": [{}, {"1": "main"}]}


def _legacy_entry_shape_still_renders(host_client, tournament, stage):
    match = MatchFactory(stage=stage)
    entry = _strip_record(log_change(match, action=UPDATE, changes=LEGACY))

    before, after, changed, rebuilt = states(entry)
    assert changed == set()  # neither is an audited field of Match
    assert rebuilt == (True, True)
    assert before["home team"] == after["home team"] == str(match.home_team)

    response = host_client.get(reverse("tournament:activity", kwargs={"slug": tournament.slug}))
    assert response.status_code == 200
    assert '<span class="diff-new">1: main</span>' in response.content.decode()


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


def _old_style_matches(stage, count):
    for _ in range(count):
        match = MatchFactory(stage=stage, field=FieldFactory(tournament=stage.league.tournament))
        log_change(match, action=CREATE, changes=created_changes(match))
        _strip_record(log_change(match, action=UPDATE, changes={"comment": ["", "x"]}))


def _query_count_does_not_grow_with_the_rows(host_client, tournament, stage):
    url = reverse("tournament:activity", kwargs={"slug": tournament.slug})
    matches_only = {"what": ContentType.objects.get_for_model(Match).pk}
    _old_style_matches(stage, 2)
    host_client.get(url, matches_only)  # warm the per-process caches
    with CaptureQueriesContext(connection) as few:
        host_client.get(url, matches_only)
    _old_style_matches(stage, 3)
    with CaptureQueriesContext(connection) as many:
        response = host_client.get(url, matches_only)

    # 5 matches, each a create and an update to reconstruct, each on its own field and teams.
    assert len(response.context["rows"]) == 10 + 5  # plus the factories' own creates
    assert len(many) == len(few)


def _league_role_assignments(tournament, count):
    for _ in range(count):
        role = RoleFactory(tournament=tournament, league=LeagueFactory(tournament=tournament))
        RoleAssignmentFactory(person__tournament=tournament, role=role)


def _query_count_does_not_grow_with_nullable_foreign_keys(host_client, tournament):
    # A volunteer role's name reads its league, a nullable foreign key that a bare
    # select_related() leaves out.
    url = reverse("tournament:activity", kwargs={"slug": tournament.slug})
    assignments_only = {"what": ContentType.objects.get_for_model(RoleAssignment).pk}
    _league_role_assignments(tournament, 2)
    host_client.get(url, assignments_only)  # warm the per-process caches
    with CaptureQueriesContext(connection) as few:
        host_client.get(url, assignments_only)
    _league_role_assignments(tournament, 3)
    with CaptureQueriesContext(connection) as many:
        response = host_client.get(url, assignments_only)

    assert len(response.context["rows"]) == 5
    after = {value for _, value, _ in response.context["rows"][0]["after"].rows}
    assert any(value and " Role " in value for value in after)  # "<league abbrev> Role n"
    assert len(many) == len(few)


def _masked_choices_read_as_redacted_on_the_page_and_in_the_csv(host_client, tournament):
    # gender and country have choices; a masked value is none of them, and must still read
    # as set ("[redacted]"), never as blank, while a cleared one reads as blank.
    volunteer = PersonFactory(tournament=tournament, notes="Secret allergy", external_id="EXT-9917")
    volunteer.gender, volunteer.country = "male", "DE"
    volunteer.save()
    volunteer.gender, volunteer.country = "", ""
    volunteer.save()
    url = reverse("tournament:activity", kwargs={"slug": tournament.slug})
    volunteers_only = {"what": ContentType.objects.get_for_model(Person).pk}

    response = host_client.get(url, volunteers_only)
    cleared, changed, _created = response.context["rows"]  # newest first
    assert ("gender", "[redacted]", "[redacted]") in changed["changes"]
    assert ("country", "[redacted]", "[redacted]") in changed["changes"]
    assert ("gender", "[redacted]", "—") in cleared["changes"]
    assert ("country", "[redacted]", "—") in cleared["changes"]
    before = {label: value for label, value, _ in changed["before"].rows}
    after = {label: value for label, value, _ in cleared["after"].rows}
    assert before["gender"] == before["country"] == "[redacted]"
    assert after["gender"] == after["country"] == "—"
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
    assert "country: [redacted] → [redacted]" in body
    for secret in ("Secret", "Female", "Male", "Slovakia", "Germany", "EXT-9917"):
        assert secret not in body
    assert "external id: [redacted]" in body


def _values(side):
    return {label: value for label, value, _ in side.rows}


def _many_to_many_fields_show_their_full_membership(tournament):
    first, second = LeagueFactory(tournament=tournament), LeagueFactory(tournament=tournament)
    field = FieldFactory(tournament=tournament)
    field.leagues.set([first])
    field.leagues.add(second)
    field.leagues.remove(first)
    created, *links = entries_for(field)
    assert len(links) == 3

    before, after, _, _ = states(created)
    assert before is None and after["leagues"] == "—"
    expected = [
        ("—", str(first)),
        (str(first), ", ".join(sorted([str(first), str(second)]))),
        (", ".join(sorted([str(first), str(second)])), str(second)),
    ]
    for entry, (old, new) in zip(links, expected, strict=True):
        before, after, changed, rebuilt = states(entry)
        assert (before["leagues"], after["leagues"]) == (old, new)
        assert changed == {"leagues"}
        assert rebuilt == (False, False)  # the membership is replayed, not a rebuilt record


def _a_volunteers_past_tournaments_are_masked(tournament):
    # #692: the log says that the list changed, never which tournaments are on it; the record
    # columns leave the field out (its entries name no member to replay).
    event = VolunteerEventFactory(tournament=tournament)
    volunteer = PersonFactory(tournament=tournament)
    volunteer.experience.add(event)
    volunteer.first_name = "Renamed"
    volunteer.save()
    volunteer.experience.remove(event)
    _, added, renamed, removed = (_strip_record(e) for e in entries_for(volunteer))
    for entry, operation in ((added, "add"), (removed, "delete")):
        link = entry.changes_dict["experience"]
        assert (link["operation"], link["objects"]) == (operation, ["[redacted]"])
    for entry in (added, renamed, removed):
        before, after, _, _ = states(entry)
        assert "experience" not in before and "experience" not in after
        assert event.name not in json.dumps([before, after])
    assert states(renamed)[2] == {"first name"}


def _membership_changed_from_the_other_side_reads_unknown(tournament):
    league = LeagueFactory(tournament=tournament)
    field = FieldFactory(tournament=tournament)
    field.leagues.add(league)
    entry = entries_for(field)[-1]
    league.fields.remove(field)  # logged on the League, not on the Field's history
    before, after, _, _ = states(entry)
    assert before["leagues"] == "—"  # both directions agree on the start
    assert after["leagues"] is None  # the entries say one league, the row none


def _value_over_the_limit_reads_unknown_on_both_sides_also_rebuilt(stage):
    long = "x" * 2001
    match = MatchFactory(stage=stage, comment=long)
    created = entries_for(match)[0]
    match.comment = "short"
    match.save()
    match.comment = long + "y"
    match.save()
    _, to_short, to_long = entries_for(match)
    assert states(created)[1]["comment"] is None
    for entry in (to_short, to_long):
        assert "comment" in states(entry)[2]  # still marked changed
    assert states(to_short)[0]["comment"] is None
    assert states(to_short)[1]["comment"] == "short"
    assert states(to_long)[0]["comment"] == "short"
    assert states(to_long)[1]["comment"] is None
    # The current row is long too: an older entry must not fill it back in.
    stripped = _strip_record(to_short)
    assert states(stripped)[0]["comment"] is None
    assert states(stripped)[1]["comment"] == "short"
    assert states(_strip_record(to_long))[1]["comment"] is None


def _as_auditlog_clear(entry):
    """The entry as auditlog's own receiver writes a ``clear()``: every league of the site
    listed as removed, and no exactness flag."""
    data = {k: v for k, v in entry.additional_data.items() if k != LINKS_EXACT}
    leagues = {
        "type": "m2m",
        "operation": "delete",
        "objects": [str(x) for x in League.objects.all()],
    }
    LogEntry.objects.filter(pk=entry.pk).update(changes={"leagues": leagues}, additional_data=data)
    entry.refresh_from_db()
    return entry


def _a_cleared_membership_reads_its_real_members(tournament):
    first, second = LeagueFactory(tournament=tournament), LeagueFactory(tournament=tournament)
    LeagueFactory(tournament=tournament)  # never a member
    field = FieldFactory(tournament=tournament)
    field.leagues.set([first, second])
    field.leagues.clear()
    _, added, cleared = entries_for(field)
    both = ", ".join(sorted([str(first), str(second)]))
    assert (states(added)[0]["leagues"], states(added)[1]["leagues"]) == ("—", both)
    assert (states(cleared)[0]["leagues"], states(cleared)[1]["leagues"]) == (both, "—")


def _a_cleared_membership_logged_before_the_create_reads_from_the_row(tournament):
    """No create entry: only the backward replay knows the membership, so it must be exact."""
    from auditlog.context import disable_auditlog

    first = LeagueFactory(tournament=tournament)
    LeagueFactory(tournament=tournament)
    with disable_auditlog():
        field = FieldFactory(tournament=tournament)
        field.leagues.add(first)
    field.leagues.clear()
    (cleared,) = entries_for(field)
    assert (states(cleared)[0]["leagues"], states(cleared)[1]["leagues"]) == (str(first), "—")


def _an_auditlog_clear_entry_leaves_the_membership_before_it_unknown(tournament):
    """Logged by auditlog's own receiver (as before core.activity.audit swapped it), a clear lists
    every league as removed. Undoing it would claim them all, so before it is unknown;
    after it, nothing is left either way."""
    from auditlog.context import disable_auditlog

    first = LeagueFactory(tournament=tournament)
    LeagueFactory(tournament=tournament)
    with disable_auditlog():
        old = FieldFactory(tournament=tournament)
        old.leagues.add(first)
    old.leagues.clear()
    (cleared,) = [_as_auditlog_clear(e) for e in entries_for(old)]
    assert (states(cleared)[0]["leagues"], states(cleared)[1]["leagues"]) == (None, "—")

    field = FieldFactory(tournament=tournament)
    field.leagues.add(first)
    field.leagues.clear()
    created, added, cleared = entries_for(field)
    _as_auditlog_clear(cleared)
    assert states(created)[1]["leagues"] == "—"
    # Before the clear the replay from the row no longer knows, so it cannot confirm these.
    assert (states(added)[0]["leagues"], states(added)[1]["leagues"]) == (None, None)
    assert (states(cleared)[0]["leagues"], states(cleared)[1]["leagues"]) == (None, "—")


def test_the_match_lifecycle_reads_before_and_after_on_the_page_and_in_the_csv(
    host_client, tournament, lifecycle
):
    _match_lifecycle_before_and_after(lifecycle)
    _csv_has_before_and_after(host_client, tournament, lifecycle)
    _older_update_is_reconstructed_from_the_other_entries(lifecycle)


@pytest.mark.sweep
def test_each_record_is_rebuilt_masked_or_unknown_where_the_log_cannot_tell(
    host_client, tournament, stage
):
    _delete_shows_only_before(tournament)
    _fields_on_which_the_log_and_the_row_disagree_are_unknown(stage)
    _unknown_when_nothing_else_is_logged_and_the_row_is_gone(stage)
    _masked_fields_stay_masked(tournament)
    _legacy_entry_shape_still_renders(host_client, tournament, stage)
    _many_to_many_fields_show_their_full_membership(tournament)
    _a_volunteers_past_tournaments_are_masked(tournament)
    _membership_changed_from_the_other_side_reads_unknown(tournament)
    _value_over_the_limit_reads_unknown_on_both_sides_also_rebuilt(stage)
    _a_cleared_membership_reads_its_real_members(tournament)
    _a_cleared_membership_logged_before_the_create_reads_from_the_row(tournament)
    _an_auditlog_clear_entry_leaves_the_membership_before_it_unknown(tournament)


@pytest.mark.sweep
def test_the_record_columns_stay_flat_in_queries_and_masked(host_client, tournament, stage):
    LogEntry.objects.all().delete()
    _query_count_does_not_grow_with_the_rows(host_client, tournament, stage)
    LogEntry.objects.all().delete()
    _query_count_does_not_grow_with_nullable_foreign_keys(host_client, tournament)
    LogEntry.objects.all().delete()
    _masked_choices_read_as_redacted_on_the_page_and_in_the_csv(host_client, tournament)
