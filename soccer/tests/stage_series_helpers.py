"""Stage series helpers shared by the series and advance tests: teams, a groups-then-knockout
series, and played group matches."""

from django.utils import timezone

from core.tests.factories import TeamFactory, UserFactory
from soccer.models import Match
from soccer.stages import series


def _teams(league, n):
    return [TeamFactory(league=league, name=f"T{i}", seed=i) for i in range(1, n + 1)]


def _groups(final="4"):
    return [
        series.Row(name="Groups", kind=series.GROUPS, groups=2),
        series.Row(name="Finals", kind=series.KNOCKOUT, size=final),
    ]


def _play_groups(stage):
    """The better seed (lower number) wins every match 1-0."""
    reporter = UserFactory()
    for match in Match.objects.filter(stage=stage).select_related("home_team", "away_team"):
        home_wins = match.home_team.seed < match.away_team.seed
        match.home_goals, match.away_goals = (1, 0) if home_wins else (0, 1)
        match.status = Match.Status.COMPLETED
        match.reported_by, match.reported_at = reporter, timezone.now()
        match.save()
