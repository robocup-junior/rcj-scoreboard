"""Integration tests for the match-result edit view (#27)."""

from urllib.parse import quote

import pytest
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import Match
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


def _match_for_tournament():
    tournament = TournamentFactory(is_public=True)
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(league=league)
    home = TeamFactory(league=league)
    away = TeamFactory(league=league)
    match = MatchFactory(
        stage=stage,
        home_team=home,
        away_team=away,
        status=Match.Status.SCHEDULED,
    )
    return tournament, match


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


# Characters that Django's URL reversal keeps unencoded (RFC 3986
# sub-delimiters plus a few generic-delimiter / unreserved chars).
# ``#`` is intentionally absent: it is a fragment delimiter and Django
# always percent-encodes it in path segments.
_URL_SAFE = "!$&'()*+,;=/~:@"


class TestMatchEditURL:
    def test_url_reverses(self):
        tournament, match = _match_for_tournament()
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        expected = f"/t/{tournament.slug}/matches/{quote(match.code, safe=_URL_SAFE)}/edit/"
        assert url == expected


class TestMatchEditGet:
    def test_editor_sees_form_with_hidden_version(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        client.force_login(editor)
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code == 200
        assert b'name="version"' in response.content
        assert b'type="hidden"' in response.content
        # Status select reflects the allowed transitions from scheduled.
        assert b'value="completed"' in response.content
        assert b'value="forfeited"' in response.content
        assert b'value="cancelled"' in response.content
        # withdrawn_forfeit must NOT appear as an option.
        assert b'value="withdrawn_forfeit"' not in response.content

    def test_terminal_status_renders_readonly(self, client):
        tournament, match = _match_for_tournament()
        editor = _editor(tournament)
        # Force the match into a terminal state via direct update
        # (model save() would reject the transition without the proper
        # chain). The CheckConstraint still allows 'cancelled' as a
        # status value.
        Match.objects.filter(pk=match.pk).update(status=Match.Status.CANCELLED)
        client.force_login(editor)
        url = reverse(
            "soccer:match_edit",
            kwargs={"slug": tournament.slug, "code": match.code},
        )
        response = client.get(url)
        assert response.status_code == 200
        assert b"terminal" in response.content.lower()
        # No form — terminal template has no submit button for the form.
        assert b'name="version"' not in response.content
