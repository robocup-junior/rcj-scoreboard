"""Helpers shared between tests, moved out of ``test_match_edit_view``."""

from django.db.models import F
from django.utils import timezone

from soccer.models import Match
from tests.audit_guard import unlogged_writes
from tests.helpers import url


def _url(match):
    return url("soccer:match_edit", match)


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
