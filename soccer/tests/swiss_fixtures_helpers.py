"""Helpers shared between tests, moved out of ``test_swiss_fixtures``."""

from soccer.models import Match
from soccer.tests.factories import report_match


def _play(round_, *, cancel_first=False):
    """Complete every regular match of ``round_``: the lower team pk wins 2:1."""
    regular = list(round_.matches.filter(is_bye=False).order_by("sequence"))
    if cancel_first:
        cancelled = regular.pop(0)
        cancelled.status = Match.Status.CANCELLED
        cancelled.save()
    for m in regular:
        home_wins = m.home_team_id < m.away_team_id
        report_match(m, *((2, 1) if home_wins else (1, 2)))
