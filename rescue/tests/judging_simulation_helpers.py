"""Helpers shared between tests, moved out of ``test_judging_simulation``."""

from django.urls import reverse

from core.tests.factories import StageFactory, TournamentFactory
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_SIMULATION
from rescue.tests.factories import RescueFieldFactory, RescueRunFactory
from rescue.tests.views_helpers import _rescue_league


def _simulation_stage(tournament=None):
    tournament = tournament or TournamentFactory()
    league = _rescue_league(tournament)
    return StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_SIMULATION
    )


def _simulation_run(stage, **overrides):
    """Simulation runs never carry a map (MAP_STAGE_TYPES is Line/Maze only)."""
    field = RescueFieldFactory(tournament=stage.league.tournament)
    return RescueRunFactory(stage=stage, map=None, field=field, **overrides)


def _judge_url(tournament, league, stage, run):
    return reverse(
        "rescue:stage_run_judge_simulation",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )
