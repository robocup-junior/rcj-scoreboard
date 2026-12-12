"""Helpers shared between tests, moved out of ``test_overall_results``."""

from django.urls import reverse
from django.utils import timezone

from core.tests.factories import StageEntryFactory, StageFactory, TeamFactory, UserFactory
from soccer.models import Match
from soccer.tests.factories import MatchFactory


def _finished_stage(public_tournament, league):
    stage = StageFactory(league=league)
    a, b = (TeamFactory(league=league, name=n) for n in ("Alpha", "Bravo"))
    for t in (a, b):
        StageEntryFactory(stage=stage, team=t)
    MatchFactory(
        stage=stage,
        home_team=a,
        away_team=b,
        status=Match.Status.COMPLETED,
        home_goals=2,
        away_goals=0,
        reported_by=UserFactory(),
        reported_at=timezone.now(),
    )
    return stage


def _urls(stage):
    kw = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev}
    return (
        reverse("soccer:stage_standings", kwargs={**kw, "pk": stage.pk}),
        reverse("soccer:final_ranking_publish", kwargs=kw),
    )


def _items(league):
    from core.scopes import StaffSnapshot
    from core.setup.todo import TodoContext, league_todo

    ctx = TodoContext.load(
        league.tournament, staff=StaffSnapshot(everything=True), leagues=[league]
    )
    return {i.step: i for i in league_todo(league, ctx=ctx)}
