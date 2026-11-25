"""Write-time tags on audit entries (#399 PR 1): ``core.activity.tags`` and its hooks."""

import datetime
import json
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.activity import audit
from core.activity.audit import (
    AuditScopeError,
    audit_context,
    created_changes,
    import_context,
    log_bulk,
    log_change,
    scoped_models,
    site_entries,
)
from core.activity.tags import (
    ACCESS_EVENTS,
    CATEGORIES,
    EVENTS,
    FORFEIT_STATUSES,
    REPORTED_STATUSES,
    TAG_VERSION,
    TAGS,
    UPDATE,
    Tags,
    classify,
    involvement,
)
from core.models import Field, RegionAdmin, StaffGrant, Team
from core.tests import factories
from soccer.fixtures import generate_fixtures
from soccer.models import Match, MatchCapabilityToken
from soccer.tests import factories as soccer_factories
from soccer.tests.referee_api_helpers import mint_scorer_token

pytestmark = pytest.mark.django_db

CREATE, DELETE = LogEntry.Action.CREATE, LogEntry.Action.DELETE


def _latest(obj, action=None, *, pk=None):
    """``obj``'s newest entry (of ``action``); pass ``pk`` once ``obj`` is deleted."""
    entries = LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(obj),
        object_pk=str(obj.pk if pk is None else pk),
    )
    if action is not None:
        entries = entries.filter(action=action)
    return entries.latest("id")


def _scheduled_match(stage, **kwargs):
    """A match a referee can be assigned to: it starts on the tournament's first day."""
    tournament = stage.league.tournament
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(9), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )
    return soccer_factories.MatchFactory(
        stage=stage, scheduled_start=start, duration=datetime.timedelta(minutes=25), **kwargs
    )


def _walk(model, path):
    """Fail unless ``path`` names real fields from ``model`` (the last hop an attname)."""
    *hops, last = path.split("__")
    for hop in hops:
        model = model._meta.get_field(hop).related_model
    if last != "pk" and last not in {f.attname for f in model._meta.concrete_fields}:
        model._meta.get_field(last)  # raises for a typo


# --- Declarations -----------------------------------------------------------------------


def test_every_scoped_model_declares_involvement():
    """Like ``UNAUDITED``: a new audit-scoped model (#402's, say) fails here until ``TAGS``
    says what its entries involve, or why they involve nothing."""
    scoped = {model._meta.label: model for model in scoped_models()}
    missing = sorted(set(scoped) - set(TAGS))
    assert not missing, f"Declare these in core.activity.tags.TAGS: {missing}"
    assert not set(TAGS) - set(scoped), "stale TAGS rows"
    for label, tags in TAGS.items():
        assert tags.category in CATEGORIES
        assert tags.paths(UPDATE) or tags.none.strip(), label
        for path in tags.paths(UPDATE):
            try:
                _walk(scoped[label], path)
            except FieldDoesNotExist as exc:
                pytest.fail(f"{label}: {path}: {exc}")
        for name in tags.links:
            assert name in {f.name for f in scoped[label]._meta.many_to_many}, (label, name)


def test_a_declaration_without_paths_must_say_why():
    with pytest.raises(ValueError):
        Tags("setup")
    with pytest.raises(ValueError):
        Tags("setup", leagues=("league_id",), none="but why")
    with pytest.raises(ValueError):
        Tags("nonsense", none="x")


def test_match_status_names_match_the_model():
    assert set(Match.REPORTED_STATUSES) == REPORTED_STATUSES
    assert {Match.Status.FORFEITED, Match.Status.WITHDRAWN_FORFEIT} == FORFEIT_STATUSES
    assert {"scheduled", "completed", "cancelled"} <= set(Match.Status.values)


def test_involvement_reads_recorded_strings_too():
    # The backfill feeds auditlog's recorded values ("12", "None") to the same function.
    values = {
        "stage__league_id": "3",
        "home_team_id": "12",
        "away_team_id": "None",
        "field_id": None,
        "match_referees__referee_id": ["5", 4, "5"],
        "pk": "9",
        "code": "SE-12",
    }
    assert involvement(TAGS["soccer.Match"], values) == {
        "league_ids": [3],
        "team_ids": [12],
        "referee_ids": [4, 5],
        "match_id": 9,
        "match_code": "SE-12",
    }


# --- Event and category rules -----------------------------------------------------------


@pytest.mark.parametrize(
    "changes,record,event",
    [
        ({"status": ["scheduled", "completed"], "home_goals": ["None", "2"]}, {}, "result_entered"),
        ({"home_goals": ["2", "3"]}, {"status": "completed"}, "result_corrected"),
        ({"status": ["completed", "forfeited"]}, {}, "forfeited"),
        ({"status": ["scheduled", "withdrawn_forfeit"]}, {}, "forfeited"),
        ({"status": ["scheduled", "cancelled"]}, {}, "cancelled"),
        ({"status": ["completed", "scheduled"]}, {}, "match_reopen"),
        ({"scheduled_start": ["None", "2026-07-01 09:00:00+00:00"]}, {}, "rescheduled"),
        ({"field": ["1", "2"]}, {"status": "scheduled"}, "rescheduled"),
        ({"home_goals": ["None", "1"]}, {"status": "scheduled"}, None),
        ({"comment": ["", "x"]}, {"status": "completed"}, None),
    ],
)
def test_match_update_events(changes, record, event):
    assert classify("soccer.Match", UPDATE, changes, record=record) == ("gameplay", event)


def test_an_explicit_event_wins_and_access_events_make_access_entries():
    assert classify("soccer.Match", UPDATE, {"status": ["completed", "scheduled"]}) == (
        "gameplay",
        "match_reopen",
    )
    assert classify("core.Tournament", UPDATE, {"is_archived": ["False", "True"]}) == (
        "access",
        "archived",
    )
    assert classify("core.Tournament", UPDATE, {"name": ["a", "b"]}) == ("setup", None)
    assert classify("soccer.Match", UPDATE, {}, event="rescheduled") == ("gameplay", "rescheduled")
    assert set(EVENTS) >= ACCESS_EVENTS


# --- What the hooks write ---------------------------------------------------------------


def test_a_result_entry_involves_both_teams_its_league_field_and_referees(
    scorer_client, scorer, stage
):
    field = factories.FieldFactory(tournament=stage.league.tournament)
    field.leagues.add(stage.league)
    match = _scheduled_match(stage, field=field)
    referee = soccer_factories.MatchRefereeFactory(match=match).referee
    url = reverse(
        "soccer:match_result_json",
        kwargs={"slug": stage.league.tournament.slug, "number": match.number},
    )
    body = {"home_goals": 2, "away_goals": 1, "version": match.version}
    response = scorer_client.post(url, data=json.dumps(body), content_type="application/json")
    assert response.status_code == 200

    data = _latest(match, UPDATE).additional_data
    assert data["involves"] == {
        "league_ids": [stage.league_id],
        "team_ids": sorted([match.home_team_id, match.away_team_id]),
        "referee_ids": [referee.pk],
        "field_ids": [field.pk],
        "match_id": match.pk,
        "match_code": match.code,
        "user_ids": [scorer.pk],
    }
    assert (data["category"], data["event"], data["source"]) == (
        "gameplay",
        "result_entered",
        "web",
    )
    assert data["tag_v"] == TAG_VERSION


def test_a_referee_assignment_names_its_referee_and_match():
    assignment = soccer_factories.MatchRefereeFactory()
    match = assignment.match
    data = _latest(assignment, CREATE).additional_data
    assert data["involves"]["referee_ids"] == [assignment.referee_id]
    assert data["involves"]["match_code"] == match.code
    assert set(data["involves"]["team_ids"]) == {match.home_team_id, match.away_team_id}
    assert (data["category"], data["event"], data["source"]) == (
        "gameplay",
        "referee_assigned",
        "system",
    )
    pk = assignment.pk
    assignment.delete()
    assert _latest(assignment, DELETE, pk=pk).additional_data["event"] == "referee_removed"


def test_a_fresh_match_reads_no_referees():
    match = soccer_factories.MatchFactory()
    assert "referee_ids" not in _latest(match, CREATE).additional_data["involves"]


def test_referee_app_writes_are_tagged_referee_app(client):
    match = soccer_factories.MatchFactory()
    _, raw, _ = mint_scorer_token(match)
    response = client.post(
        reverse("soccer_api:match_result"),
        data={"home_goals": 1, "away_goals": 0, "version": match.version, "idempotency_key": "k"},
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {raw}",
    )
    assert response.status_code == 200
    assert _latest(match, UPDATE).additional_data["source"] == "referee_app"


def test_referee_app_links_are_access_entries():
    match = soccer_factories.MatchFactory()
    token, _ = MatchCapabilityToken.mint(
        match=match, created_by=factories.UserFactory(), ttl=datetime.timedelta(hours=1)
    )
    issued = log_change(token, action=CREATE, changes={"match": ["None", str(match.pk)]})
    revoked = log_change(token, action=UPDATE, changes={"revoked_at": ["None", "2026-01-01"]})
    for entry, event in ((issued, "link_issued"), (revoked, "link_revoked")):
        assert (entry.additional_data["category"], entry.additional_data["event"]) == (
            "access",
            event,
        )
        assert entry.additional_data["involves"]["match_id"] == match.pk


def test_archive_hosts_and_roles_are_access_entries(tournament):
    tournament.is_archived = True
    tournament.save()
    archived = _latest(tournament, UPDATE).additional_data
    assert (archived["category"], archived["event"], archived["involves"]) == (
        "access",
        "archived",
        {},
    )
    membership = factories.TournamentMembershipFactory(tournament=tournament)
    assert _latest(membership, CREATE).additional_data["event"] == "host_added"
    grant = StaffGrant.objects.create(
        user=factories.UserFactory(), tournament=tournament, role="soccer.scorekeeper"
    )
    assert _latest(grant, CREATE).additional_data["event"] == "role_granted"


def test_a_field_link_involves_the_league_it_removed(league):
    field = factories.FieldFactory(tournament=league.tournament)
    field.leagues.add(league)
    added = _latest(field)
    assert added.additional_data["involves"]["league_ids"] == [league.pk]
    field.leagues.remove(league)
    removed = _latest(field)
    assert removed.additional_data["involves"] == {
        "league_ids": [league.pk],
        "field_ids": [field.pk],
    }


def test_a_cascade_delete_keeps_the_ids_read_before_it(stage):
    match = _scheduled_match(stage)
    assignment = soccer_factories.MatchRefereeFactory(match=match)
    teams = sorted([match.home_team_id, match.away_team_id])
    match_pk, assignment_pk = match.pk, assignment.pk
    stage.delete()  # stage -> matches -> referee rows
    data = _latest(match, DELETE, pk=match_pk).additional_data
    assert data["involves"] == {
        "league_ids": [stage.league_id],
        "team_ids": teams,
        "match_id": match_pk,
        "match_code": match.code,
    }
    data = _latest(assignment, DELETE, pk=assignment_pk).additional_data
    assert data["involves"]["referee_ids"] == [assignment.referee_id]
    assert data["involves"]["team_ids"] == teams


def test_bulk_logged_entries_carry_tags(league):
    teams = [factories.TeamFactory.build(league=league, name=f"T{i}") for i in range(3)]
    Team.objects.bulk_create(teams)
    entries = log_bulk(teams, action=CREATE, changes_for=created_changes)
    for team, entry in zip(teams, entries, strict=True):
        assert entry.additional_data["involves"] == {
            "league_ids": [league.pk],
            "team_ids": [team.pk],
        }
        assert entry.additional_data["category"] == "setup"


def test_site_entries_get_no_tags(tournament):
    RegionAdmin.objects.create(user=factories.UserFactory(), region=tournament.region)
    for entry in site_entries():
        assert not {"involves", "category", "tag_v", "source"} & set(entry.additional_data)


# --- Markers ----------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["involves", "category", "tag_v"])
def test_markers_cannot_set_derived_tags(key):
    match = soccer_factories.MatchFactory()
    with pytest.raises(AuditScopeError), audit_context(additional_data={key: {}}):
        pass
    with pytest.raises(AuditScopeError):
        log_change(match, action=UPDATE, changes={}, extra={key: {}})


@pytest.mark.parametrize("marker", [{"source": "carrier_pigeon"}, {"event": "imported"}])
def test_unknown_sources_and_events_are_refused(marker):
    match = soccer_factories.MatchFactory()
    with pytest.raises(ValueError), audit_context(additional_data=marker):
        pass
    with pytest.raises(ValueError):
        log_change(match, action=UPDATE, changes={}, extra=marker)
    with pytest.raises(ValueError):  # around the audit layer, too
        LogEntry.objects.create(
            content_type_id=_latest(match).content_type_id,
            object_pk=str(match.pk),
            object_repr="x",
            action=UPDATE,
            additional_data={"tournament_id": match.stage.league.tournament_id, **marker},
        )


def test_an_import_marks_its_source_and_kind(league):
    with import_context("team_csv"):
        team = factories.TeamFactory(league=league)
    data = _latest(team, CREATE).additional_data
    assert (data["source"], data["import"], data["category"]) == ("import", "team_csv", "setup")


def test_team_csv_import_is_tagged_as_an_import(host_client, league):
    from django.core.files.uploadedfile import SimpleUploadedFile

    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev}
    body = b"name,country,seed,start_number,mentor_name,mentor_email,members\nAlice,SK,,,,,\n"
    upload = SimpleUploadedFile("teams.csv", body, content_type="text/csv")
    host_client.post(reverse("tournament:team_import", kwargs=kwargs), {"csv_file": upload})
    host_client.post(reverse("tournament:team_import_confirm", kwargs=kwargs))
    data = _latest(Team.objects.get(league=league, name="Alice"), CREATE).additional_data
    assert (data["source"], data["import"]) == ("import", "team_csv")


# --- Query budget -----------------------------------------------------------------------


@pytest.fixture
def tag_queries(monkeypatch):
    """Queries run while reading ``involves`` (what tagging adds to a write), per call."""
    counts = []
    real = audit.involves_of

    def counted(obj, action):
        with CaptureQueriesContext(connection) as ctx:
            result = real(obj, action)
        counts.append(len(ctx))
        return result

    monkeypatch.setattr(audit, "involves_of", counted)
    return counts


def test_entering_a_result_adds_at_most_one_query(scorer_client, stage, tag_queries):
    match = _scheduled_match(stage)
    soccer_factories.MatchRefereeFactory(match=match)
    tag_queries.clear()
    url = reverse(
        "soccer:match_result_json",
        kwargs={"slug": stage.league.tournament.slug, "number": match.number},
    )
    body = {"home_goals": 2, "away_goals": 1, "version": match.version}
    assert (
        scorer_client.post(url, json.dumps(body), content_type="application/json").status_code
        == 200
    )
    assert tag_queries and sum(tag_queries) <= 1


@pytest.mark.parametrize("teams", [4, 8])
def test_generating_fixtures_adds_no_query_per_match(stage, teams, tag_queries):
    soccer_factories.SoccerStageConfigFactory(stage=stage)
    for _ in range(teams):
        factories.StageEntryFactory(stage=stage, team=factories.TeamFactory(league=stage.league))
    tag_queries.clear()
    generate_fixtures(stage)
    assert Match.objects.filter(stage=stage).count() == teams * (teams - 1) // 2
    assert len(tag_queries) >= teams and sum(tag_queries) == 0


def test_field_writes_read_their_leagues_in_one_query(league, tag_queries):
    field = Field.objects.create(tournament=league.tournament, name="F1")
    field.leagues.add(league)
    assert tag_queries == [0, 1]  # the create reads no league; the link entry reads them


def test_a_volunteer_role_involves_its_league(league):
    role = factories.VolunteerRoleFactory(tournament=league.tournament, league=league)
    assert _latest(role, CREATE).additional_data["involves"] == {"league_ids": [league.pk]}
    general = factories.VolunteerRoleFactory(tournament=league.tournament)
    assert (
        "involves" not in _latest(general, CREATE).additional_data
        or not _latest(general, CREATE).additional_data["involves"]
    )


def test_a_logged_entry_leaves_no_action_note_on_the_instance(league):
    team = factories.TeamFactory(league=league)
    team.name = "Renamed"
    team.save()
    assert "_audit_action" not in team.__dict__


def test_bulk_match_updates_read_their_referees_in_one_query(stage):
    matches = [_scheduled_match(stage) for _ in range(3)]
    referees = [soccer_factories.MatchRefereeFactory(match=m).referee_id for m in matches]
    rows = list(Match.objects.filter(stage=stage).select_related("stage__league").order_by("pk"))
    with CaptureQueriesContext(connection) as ctx:
        entries = log_bulk(rows, action=UPDATE, changes_for=lambda m: {"comment": ["", "x"]})
    assert len(ctx) == len(rows) + 1  # one insert per entry, one read of the referees
    assert [e.additional_data["involves"]["referee_ids"] for e in entries] == [
        [r] for r in referees
    ]
    assert not any(row._prefetched_objects_cache for row in rows)  # no stale list left
