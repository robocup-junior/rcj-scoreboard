# soccer/tests/test_api_match_result.py
import datetime as dt

import pytest
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import Match, MatchCapabilityToken, ResultSubmission
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db

URL = None  # resolved per test via reverse


def _setup():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league),
        away_team=TeamFactory(league=league),
        status=Match.Status.SCHEDULED,
    )
    editor = UserFactory()
    TournamentMembershipFactory(
        user=editor, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    token, raw = MatchCapabilityToken.mint(
        match=match, created_by=editor, ttl=dt.timedelta(hours=3)
    )
    return match, token, raw, editor


def _post(client, raw, body):
    return client.post(
        reverse("soccer_api:match_result"),
        data=body,
        content_type="application/json",
        HTTP_AUTHORIZATION=f"Bearer {raw}",
    )


def test_happy_path_completes_match(client):
    match, token, raw, editor = _setup()
    resp = _post(
        client,
        raw,
        {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ok"] is True and body["home_goals"] == 2
    match.refresh_from_db()
    assert match.status == Match.Status.COMPLETED
    assert match.reported_by_id == editor.pk
    token.refresh_from_db()
    assert token.consumed_at is not None


def test_replay_same_key_returns_original_200(client):
    match, token, raw, _ = _setup()
    body = {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"}
    first = _post(client, raw, body)
    second = _post(client, raw, body)
    assert second.status_code == 200
    assert second.json() == first.json()
    assert ResultSubmission.objects.filter(token=token, idempotency_key="k1").count() == 1


def test_same_key_different_payload_is_409_reuse(client):
    match, _token, raw, _ = _setup()
    _post(
        client,
        raw,
        {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"},
    )
    resp = _post(
        client,
        raw,
        {"home_goals": 5, "away_goals": 5, "version": match.version, "idempotency_key": "k1"},
    )
    assert resp.status_code == 409
    assert resp.json()["reason"] == "idempotency_key_reused"


def test_stale_version_while_scheduled_is_conflict(client):
    match, _token, raw, _ = _setup()
    Match.objects.filter(pk=match.pk).update(version=match.version + 1)
    resp = _post(
        client,
        raw,
        {"home_goals": 1, "away_goals": 0, "version": match.version, "idempotency_key": "k1"},
    )
    assert resp.status_code == 409
    assert resp.json()["reason"] == "conflict"


def test_host_completed_first_is_terminal(client):
    match, _token, raw, _editor = _setup()
    Match.objects.filter(pk=match.pk).update(
        status=Match.Status.COMPLETED, home_goals=3, away_goals=3, reported_by=UserFactory()
    )
    resp = _post(
        client,
        raw,
        {"home_goals": 1, "away_goals": 0, "version": match.version, "idempotency_key": "k1"},
    )
    assert resp.status_code == 409
    assert resp.json()["reason"] == "terminal"


def test_recognize_own_committed_write_after_lost_response(client):
    # Simulate: CAS already committed our result, but the ResultSubmission
    # row was never written (crash). A retry must return 200, not 409.
    match, _token, raw, editor = _setup()
    Match.objects.filter(pk=match.pk).update(
        status=Match.Status.COMPLETED, home_goals=2, away_goals=1, reported_by=editor
    )
    resp = _post(
        client,
        raw,
        {"home_goals": 2, "away_goals": 1, "version": match.version, "idempotency_key": "k1"},
    )
    assert resp.status_code == 200
    assert resp.json()["ok"] is True


def test_missing_idempotency_key_is_422(client):
    match, _token, raw, _ = _setup()
    resp = _post(client, raw, {"home_goals": 1, "away_goals": 0, "version": match.version})
    assert resp.status_code == 422
    assert "idempotency_key" in resp.json()["errors"]
