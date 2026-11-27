"""Assigned referees may edit (and mint app links for) their own match, and nothing else."""

import datetime

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory
from django.urls import reverse

from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory, UserFactory
from soccer.api.auth import authenticate_capability_token
from soccer.models import MatchCapabilityToken, MatchReferee, Referee
from soccer.permissions import can_edit_match
from soccer.tests.factories import MatchRefereeFactory, RefereeFactory
from soccer.tests.scheduling_helpers import scheduled_match
from tests.audit_guard import unlogged_writes
from tests.helpers import make_scorer

pytestmark = pytest.mark.django_db


def _scheduled_match(tournament):
    # MatchReferee.clean() needs a timezone-aware scheduled_start.
    return scheduled_match(StageFactory(league=LeagueFactory(tournament=tournament)))


@pytest.fixture
def match():
    return _scheduled_match(TournamentFactory(is_public=True))


@pytest.fixture
def private_match():
    return _scheduled_match(TournamentFactory(is_public=False))


def _assigned_user(match, role="main"):
    user = UserFactory()
    referee = RefereeFactory(tournament=match.stage.league.tournament, person__user=user)
    MatchRefereeFactory(match=match, referee=referee, role=role)
    return user


def _make_user(kind, match):
    """A caller of the given kind relative to ``match``."""
    tournament = match.stage.league.tournament
    if kind == "scorer":
        return make_scorer(tournament)
    if kind == "assigned":
        return _assigned_user(match)
    if kind == "unassigned_referee":
        user = UserFactory()
        RefereeFactory(tournament=tournament, person__user=user)
        return user
    if kind == "other_match_referee":
        return _assigned_user(_scheduled_match(tournament))
    if kind == "plain":
        return UserFactory()
    raise ValueError(kind)


def _withdraw(user):
    with unlogged_writes("test data: a withdrawn referee"):
        Referee.objects.filter(person__user=user).update(active=False)


def _deactivate(user):
    user.is_active = False
    user.save(update_fields=["is_active"])


def _edit_url(match):
    kwargs = {"slug": match.stage.league.tournament.slug, "number": match.number}
    return reverse("soccer:match_edit", kwargs=kwargs)


def _mint_url(match):
    kwargs = {"slug": match.stage.league.tournament.slug, "number": match.number}
    return reverse("soccer:match_referee_app", kwargs=kwargs)


@pytest.mark.parametrize(
    ("kind", "allowed"),
    [
        ("scorer", True),
        ("assigned", True),
        ("unassigned_referee", False),
        ("other_match_referee", False),
        ("plain", False),
    ],
)
def test_can_edit_match(match, kind, allowed):
    assert can_edit_match(_make_user(kind, match), match) is allowed


@pytest.mark.parametrize("role", ["main", "assistant", "reserve"])
def test_any_assigned_role_can_edit(match, role):
    assert can_edit_match(_assigned_user(match, role=role), match) is True


def test_anonymous_cannot_edit(match):
    assert can_edit_match(AnonymousUser(), match) is False


@pytest.mark.parametrize("revoke", [_deactivate], ids=["inactive"])
def test_revoked_assigned_referee_cannot_edit(match, revoke):
    user = _assigned_user(match)
    revoke(user)
    assert can_edit_match(user, match) is False


@pytest.mark.parametrize(
    ("kind", "status"),
    [("assigned", 200), ("scorer", 200), ("unassigned_referee", 403), ("plain", 403)],
)
def test_edit_view_access(client, match, kind, status):
    client.force_login(_make_user(kind, match))
    resp = client.get(_edit_url(match))
    assert resp.status_code == status
    if status == 200:
        assert b'name="version"' in resp.content


@pytest.mark.parametrize(("kind", "status"), [("assigned", 200), ("unassigned_referee", 403)])
def test_mint_access(client, match, kind, status):
    client.force_login(_make_user(kind, match))
    resp = client.post(_mint_url(match))
    assert resp.status_code == status
    assert MatchCapabilityToken.objects.filter(match=match).exists() is (status == 200)


def test_assigned_referee_reaches_private_match(client, private_match):
    # Referees usually have no membership; the referee link alone grants the edit page.
    client.force_login(_assigned_user(private_match))
    assert client.get(_edit_url(private_match)).status_code == 200
    assert client.post(_mint_url(private_match)).status_code == 200
    assert MatchCapabilityToken.objects.filter(match=private_match).exists()


def test_private_match_signs_in_anonymous(client, private_match):
    url = _edit_url(private_match)
    response = client.get(url)
    assert response.status_code == 302
    assert response["Location"] == f"/accounts/login/?next={url}"


def test_signed_in_plain_user_gets_404_on_a_private_match(client, private_match):
    client.force_login(_make_user("plain", private_match))
    assert client.get(_edit_url(private_match)).status_code == 404


def test_unassigned_referee_sees_the_private_tournament_but_not_the_match(client, private_match):
    client.force_login(_make_user("unassigned_referee", private_match))
    assert client.get(_edit_url(private_match)).status_code == 403


def _delete_assignment(user):
    MatchReferee.objects.filter(referee__person__user=user).delete()


@pytest.mark.parametrize(
    "revoke",
    [None, _delete_assignment, _deactivate, _withdraw],
    ids=["live", "unassigned", "inactive", "withdrawn"],
)
def test_referee_minted_token_auth_tracks_assignment(match, revoke):
    user = _assigned_user(match)
    token, raw = MatchCapabilityToken.mint(
        match=match, created_by=user, ttl=datetime.timedelta(hours=3)
    )
    if revoke:
        revoke(user)
    authed = authenticate_capability_token(
        RequestFactory().get("/", HTTP_AUTHORIZATION=f"Bearer {raw}")
    )
    assert (authed.pk if authed else None) == (None if revoke else token.pk)
