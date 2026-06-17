# soccer/tests/test_referee_app_mint.py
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
from soccer.models import Match, MatchCapabilityToken
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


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
    return tournament, match, editor


def _url(tournament, match):
    return reverse("soccer:match_referee_app", kwargs={"slug": tournament.slug, "code": match.code})


def _edit_url(tournament, match):
    return reverse("soccer:match_edit", kwargs={"slug": tournament.slug, "code": match.code})


def test_post_mints_token_and_returns_app_link(client):
    tournament, match, editor = _setup()
    client.force_login(editor)
    resp = client.post(_url(tournament, match))
    assert resp.status_code == 200
    assert resp["Cache-Control"] == "no-store"
    assert resp["Referrer-Policy"] == "no-referrer"
    token = MatchCapabilityToken.objects.get(match=match)
    assert token.created_by_id == editor.pk
    assert b"/r/" in resp.content


def test_non_scheduled_match_does_not_mint(client):
    tournament, match, editor = _setup()
    # QuerySet.update bypasses the state machine to force a terminal-for-this-
    # endpoint status without running the full result-entry flow.
    Match.objects.filter(pk=match.pk).update(status=Match.Status.COMPLETED)
    client.force_login(editor)
    resp = client.post(_url(tournament, match))
    assert resp.status_code == 302
    assert not MatchCapabilityToken.objects.filter(match=match).exists()


def test_get_is_not_allowed(client):
    tournament, match, editor = _setup()
    client.force_login(editor)
    resp = client.get(_url(tournament, match))
    assert resp.status_code == 405


def test_anonymous_cannot_mint(client):
    tournament, match, _ = _setup()
    resp = client.post(_url(tournament, match))
    assert resp.status_code in (302, 403, 404)
    assert not MatchCapabilityToken.objects.filter(match=match).exists()


def test_button_renders_on_scheduled_match_edit_page(client):
    tournament, match, editor = _setup()
    client.force_login(editor)
    resp = client.get(_edit_url(tournament, match))
    assert resp.status_code == 200
    assert _url(tournament, match).encode() in resp.content


def test_button_hidden_on_non_scheduled_match_edit_page(client):
    tournament, match, editor = _setup()
    Match.objects.filter(pk=match.pk).update(status=Match.Status.FORFEITED)
    client.force_login(editor)
    resp = client.get(_edit_url(tournament, match))
    assert resp.status_code == 200
    assert _url(tournament, match).encode() not in resp.content
