"""Write-time tags on audit entries (#399 PR 1): ``core.activity_tags`` and its hooks."""

import datetime
import json
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core import audit
from core.activity_tags import TAG_VERSION, UPDATE, classify
from core.models import Team
from core.tests import factories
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


# --- Markers ----------------------------------------------------------------------------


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
