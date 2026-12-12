"""Helpers shared between tests, moved out of ``test_match_edit_view``."""

import pytest
from django.db.models import F
from django.urls import reverse
from django.utils import timezone

from soccer.models import Match
from soccer.tests.factories import MatchFactory
from tests.audit_guard import unlogged_writes


@pytest.fixture
def match(stage):
    return MatchFactory(stage=stage)


def _url(match):
    return reverse(
        "soccer:match_edit",
        kwargs={"slug": match.stage.league.tournament.slug, "number": match.number},
    )


def _post(client, match, **overrides):
    data = {
        "version": match.version,
        "status": "completed",
        "home_goals": "2",
        "away_goals": "1",
        "forfeit_side": "",
        "comment": "",
        **overrides,
    }
    return client.post(_url(match), data)


def _write_elsewhere(match, reporter=None, **fields):
    """Another editor's write: bumps the version under the viewer's feet."""
    tournament = match.stage.league.tournament
    values = {
        "status": Match.Status.COMPLETED,
        "home_goals": 4,
        "away_goals": 1,
        "home_points": tournament.points_win,
        "away_points": tournament.points_loss,
        "reported_by": reporter,
        "reported_at": timezone.now(),
        "version": F("version") + 1,
        **fields,
    }
    with unlogged_writes("stands in for a concurrent writer"):
        Match.objects.filter(pk=match.pk).update(**values)
