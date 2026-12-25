"""Assigned referees may edit (and mint app links for) their own match, and nothing else."""

import datetime

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory

from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory, UserFactory
from soccer.api.auth import authenticate_capability_token
from soccer.models import MatchCapabilityToken, MatchReferee, Referee
from soccer.permissions import can_edit_match
from soccer.tests.factories import MatchRefereeFactory, RefereeFactory
from soccer.tests.scheduling_helpers import scheduled_match
from tests.audit_guard import unlogged_writes
from tests.facets import scenario
from tests.helpers import change, make_caller

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _scheduled_match(tournament):
    # MatchReferee.clean() needs a timezone-aware scheduled_start.
    return scheduled_match(StageFactory(league=LeagueFactory(tournament=tournament)))


@pytest.fixture
def match():
    return _scheduled_match(TournamentFactory(is_public=True))


def _assigned_user(match, role="main"):
    user = UserFactory()
    referee = RefereeFactory(tournament=match.stage.league.tournament, person__user=user)
    MatchRefereeFactory(match=match, referee=referee, role=role)
    return user


def _make_user(kind, match):
    """A caller of the given kind relative to ``match``."""
    if kind == "other_match_referee":
        return _assigned_user(_scheduled_match(match.stage.league.tournament))
    return make_caller(kind, match.stage.league.tournament, match=match)


def _withdraw(user):
    with unlogged_writes("test data: a withdrawn referee"):
        Referee.objects.filter(person__user=user).update(active=False)


def _deactivate(user):
    change(user, is_active=False)


@pytest.mark.parametrize(
    "kind, allowed",
    [
        ("scorer", True),
        ("assigned_referee", True),
        ("referee", False),
        ("other_match_referee", False),
        ("viewer", False),
    ],
)
def facet_can_edit_match(match, kind, allowed):
    assert can_edit_match(_make_user(kind, match), match) is allowed


@pytest.mark.parametrize("role", ["main", "assistant", "reserve"])
def facet_any_assigned_role_can_edit(match, role):
    assert can_edit_match(_assigned_user(match, role=role), match) is True


def facet_anonymous_cannot_edit(match):
    assert can_edit_match(AnonymousUser(), match) is False


@pytest.mark.parametrize("revoke", [_deactivate])
def facet_revoked_assigned_referee_cannot_edit(match, revoke):
    user = _assigned_user(match)
    revoke(user)
    assert can_edit_match(user, match) is False


def _delete_assignment(user):
    MatchReferee.objects.filter(referee__person__user=user).delete()


@pytest.mark.parametrize("revoke", [None, _delete_assignment, _deactivate, _withdraw])
def facet_referee_minted_token_auth_tracks_assignment(match, revoke):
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


test_scenarios = scenario("match")
