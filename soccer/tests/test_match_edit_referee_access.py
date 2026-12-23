"""Assigned referees may edit (and mint app links for) their own match, and nothing else."""

import datetime

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory

from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory, UserFactory
from soccer.api.auth import authenticate_capability_token
from soccer.models import MatchCapabilityToken, MatchReferee, Referee
from soccer.permissions import can_edit_match
from soccer.tests.facets import cases, isolated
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


def facet_can_edit_match(match, kind, allowed):
    assert can_edit_match(_make_user(kind, match), match) is allowed


def facet_any_assigned_role_can_edit(match, role):
    assert can_edit_match(_assigned_user(match, role=role), match) is True


def facet_anonymous_cannot_edit(match):
    assert can_edit_match(AnonymousUser(), match) is False


def facet_revoked_assigned_referee_cannot_edit(match, revoke):
    user = _assigned_user(match)
    revoke(user)
    assert can_edit_match(user, match) is False


def _delete_assignment(user):
    MatchReferee.objects.filter(referee__person__user=user).delete()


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


@pytest.mark.django_db
def test_scenarios(match):
    """Facets of one world: each block runs in a rolled-back savepoint, so setup is built once."""
    for p0 in cases(
        ("kind", "allowed"),
        [
            ("scorer", True),
            ("assigned", True),
            ("unassigned_referee", False),
            ("other_match_referee", False),
            ("plain", False),
        ],
    ):
        with isolated(match):  # can_edit_match
            facet_can_edit_match(match, **p0)
    for p0 in cases("role", ["main", "assistant", "reserve"]):
        with isolated(match):  # any_assigned_role_can_edit
            facet_any_assigned_role_can_edit(match, **p0)
    with isolated(match):  # anonymous_cannot_edit
        facet_anonymous_cannot_edit(match)
    for p0 in cases("revoke", [_deactivate]):
        with isolated(match):  # revoked_assigned_referee_cannot_edit
            facet_revoked_assigned_referee_cannot_edit(match, **p0)
    for p0 in cases("revoke", [None, _delete_assignment, _deactivate, _withdraw]):
        with isolated(match):  # referee_minted_token_auth_tracks_assignment
            facet_referee_minted_token_auth_tracks_assignment(match, **p0)
