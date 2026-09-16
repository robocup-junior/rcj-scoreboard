"""Assigned referees may edit their own matches.

The web match view (:class:`~soccer.views.match_edit.MatchEditView`) and the
"Open in referee app" mint (:class:`~soccer.views.match_edit.MatchCapabilityTokenCreateView`)
were previously editor-only (tournament-wide ``can_enter_results``).
These tests pin the widened rule: a referee assigned to a *specific*
match may edit that match, but gains no rights on any other match — and
an unassigned referee is still forbidden.
"""

import datetime
import zoneinfo

import pytest
from django.contrib.auth.models import AnonymousUser
from django.test import RequestFactory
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
from soccer.api.auth import authenticate_capability_token
from soccer.models import Match, MatchCapabilityToken, MatchReferee
from soccer.permissions import can_edit_match
from soccer.tests.factories import MatchFactory, MatchRefereeFactory, RefereeFactory

pytestmark = pytest.mark.django_db


def _scheduled_match(tournament=None, is_public=True):
    """A SCHEDULED match with a timezone-aware ``scheduled_start`` so that
    ``MatchReferee`` rows can be created against it (clean() requires it)."""
    tournament = tournament or TournamentFactory(is_public=is_public)
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    start = datetime.datetime.combine(tournament.start_date, datetime.time(9, 0), tzinfo=tz)
    match = MatchFactory(
        stage=stage,
        home_team=TeamFactory(league=league),
        away_team=TeamFactory(league=league),
        status=Match.Status.SCHEDULED,
        scheduled_start=start,
        duration=datetime.timedelta(minutes=25),
    )
    return tournament, match


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    return user


def _assigned_referee_user(tournament, match, role="main"):
    """A login account linked to a Referee that is assigned to ``match``."""
    user = UserFactory()
    referee = RefereeFactory(tournament=tournament, user=user)
    MatchRefereeFactory(match=match, referee=referee, role=role)
    return user


def _edit_url(tournament, match):
    return reverse("soccer:match_edit", kwargs={"slug": tournament.slug, "code": match.code})


def _mint_url(tournament, match):
    return reverse("soccer:match_referee_app", kwargs={"slug": tournament.slug, "code": match.code})


class TestCanEditMatch:
    def test_editor_can_edit(self):
        tournament, match = _scheduled_match()
        assert can_edit_match(_editor(tournament), match) is True

    def test_assigned_referee_can_edit(self):
        tournament, match = _scheduled_match()
        user = _assigned_referee_user(tournament, match)
        assert can_edit_match(user, match) is True

    @pytest.mark.parametrize("role", ["main", "assistant", "reserve"])
    def test_any_assigned_role_can_edit(self, role):
        tournament, match = _scheduled_match()
        user = _assigned_referee_user(tournament, match, role=role)
        assert can_edit_match(user, match) is True

    def test_unassigned_referee_in_same_tournament_cannot_edit(self):
        tournament, match = _scheduled_match()
        user = UserFactory()
        RefereeFactory(tournament=tournament, user=user)  # referee, but not on this match
        assert can_edit_match(user, match) is False

    def test_referee_assigned_to_other_match_cannot_edit(self):
        """Match-scoped, not tournament-scoped: an assignment to match B in
        the same tournament grants nothing on match A."""
        tournament, match_a = _scheduled_match()
        _, match_b = _scheduled_match(tournament=tournament)
        user = _assigned_referee_user(tournament, match_b)
        assert can_edit_match(user, match_a) is False

    def test_plain_user_cannot_edit(self):
        _tournament, match = _scheduled_match()
        assert can_edit_match(UserFactory(), match) is False

    def test_anonymous_cannot_edit(self):
        _tournament, match = _scheduled_match()
        assert can_edit_match(AnonymousUser(), match) is False

    def test_inactive_assigned_referee_account_cannot_edit(self):
        """A deactivated (banned) User account fails closed even while the
        Referee row is still assigned — the referee branch gates on is_active,
        not is_authenticated (which stays True for inactive accounts)."""
        tournament, match = _scheduled_match()
        user = _assigned_referee_user(tournament, match)
        user.is_active = False
        user.save(update_fields=["is_active"])
        assert can_edit_match(user, match) is False

    def test_withdrawn_referee_cannot_edit(self):
        """Referee.active=False is the documented mid-tournament withdrawal
        switch, so it revokes access without deleting the assignment row."""
        tournament, match = _scheduled_match()
        user = _assigned_referee_user(tournament, match)
        referee = match.match_referees.get(referee__user=user).referee
        referee.active = False
        referee.save(update_fields=["active"])
        assert can_edit_match(user, match) is False


class TestMatchEditViewRefereeAccess:
    def test_assigned_referee_gets_form(self, client):
        tournament, match = _scheduled_match()
        client.force_login(_assigned_referee_user(tournament, match))
        resp = client.get(_edit_url(tournament, match))
        assert resp.status_code == 200
        assert b'name="version"' in resp.content

    def test_unassigned_referee_forbidden(self, client):
        tournament, match = _scheduled_match()
        user = UserFactory()
        RefereeFactory(tournament=tournament, user=user)
        client.force_login(user)
        resp = client.get(_edit_url(tournament, match))
        assert resp.status_code == 403

    def test_plain_user_forbidden(self, client):
        tournament, match = _scheduled_match()
        client.force_login(UserFactory())
        resp = client.get(_edit_url(tournament, match))
        assert resp.status_code == 403

    def test_editor_still_allowed(self, client):
        tournament, match = _scheduled_match()
        client.force_login(_editor(tournament))
        resp = client.get(_edit_url(tournament, match))
        assert resp.status_code == 200


class TestMintAppLinkRefereeAccess:
    def test_assigned_referee_can_mint(self, client):
        tournament, match = _scheduled_match()
        client.force_login(_assigned_referee_user(tournament, match))
        resp = client.post(_mint_url(tournament, match))
        assert resp.status_code == 200
        assert MatchCapabilityToken.objects.filter(match=match).exists()

    def test_unassigned_referee_cannot_mint(self, client):
        tournament, match = _scheduled_match()
        user = UserFactory()
        RefereeFactory(tournament=tournament, user=user)
        client.force_login(user)
        resp = client.post(_mint_url(tournament, match))
        assert resp.status_code == 403
        assert not MatchCapabilityToken.objects.filter(match=match).exists()


class TestPrivateTournamentAccess:
    """An assigned referee usually has only a Referee.user link and no
    TournamentMembership, so a private tournament is not in
    tournaments_visible_to(). The mixin must still let them reach their match
    without leaking the private tournament to anyone else."""

    def test_assigned_referee_reaches_private_match(self, client):
        tournament, match = _scheduled_match(is_public=False)
        client.force_login(_assigned_referee_user(tournament, match))
        resp = client.get(_edit_url(tournament, match))
        assert resp.status_code == 200

    def test_assigned_referee_can_mint_on_private_match(self, client):
        tournament, match = _scheduled_match(is_public=False)
        client.force_login(_assigned_referee_user(tournament, match))
        resp = client.post(_mint_url(tournament, match))
        assert resp.status_code == 200
        assert MatchCapabilityToken.objects.filter(match=match).exists()

    def test_unassigned_user_gets_404_not_403_on_private(self, client):
        """Leak-free: a non-member, non-assigned user cannot distinguish a
        private tournament's match from a nonexistent one."""
        tournament, match = _scheduled_match(is_public=False)
        user = UserFactory()
        RefereeFactory(tournament=tournament, user=user)  # in tournament, not on match
        client.force_login(user)
        resp = client.get(_edit_url(tournament, match))
        assert resp.status_code == 404

    def test_anonymous_gets_404_on_private(self, client):
        tournament, match = _scheduled_match(is_public=False)
        resp = client.get(_edit_url(tournament, match))
        assert resp.status_code == 404


class TestCapabilityTokenRefereeAuth:
    """A token minted by an assigned referee must actually authenticate against
    the referee-app API — otherwise the mint succeeds but every app request is
    rejected (the token is dead on arrival)."""

    def _req(self, raw):
        return RequestFactory().get("/", HTTP_AUTHORIZATION=f"Bearer {raw}")

    def _mint_for(self, match, user):
        return MatchCapabilityToken.mint(
            match=match, created_by=user, ttl=datetime.timedelta(hours=3)
        )

    def test_assigned_referee_token_authenticates(self):
        tournament, match = _scheduled_match()
        user = _assigned_referee_user(tournament, match)
        token, raw = self._mint_for(match, user)
        assert authenticate_capability_token(self._req(raw)).pk == token.pk

    def test_token_dies_when_assignment_removed(self):
        tournament, match = _scheduled_match()
        user = _assigned_referee_user(tournament, match)
        _token, raw = self._mint_for(match, user)
        MatchReferee.objects.filter(match=match, referee__user=user).delete()
        assert authenticate_capability_token(self._req(raw)) is None

    def test_token_dies_when_account_deactivated(self):
        tournament, match = _scheduled_match()
        user = _assigned_referee_user(tournament, match)
        _token, raw = self._mint_for(match, user)
        user.is_active = False
        user.save(update_fields=["is_active"])
        assert authenticate_capability_token(self._req(raw)) is None

    def test_token_dies_when_referee_withdrawn(self):
        tournament, match = _scheduled_match()
        user = _assigned_referee_user(tournament, match)
        _token, raw = self._mint_for(match, user)
        referee = match.match_referees.get(referee__user=user).referee
        referee.active = False
        referee.save(update_fields=["active"])
        assert authenticate_capability_token(self._req(raw)) is None
