"""Guards shared by the Rescue views: league, stage and stage-type checks."""

from django.http import Http404

from core.models import League
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_MAZE,
    RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
)
from rescue.models import MAP_STAGE_TYPES, RUN_STAGE_TYPES


def _require_rescue_league(league):
    if league.league_type != League.Type.RESCUE:
        raise Http404
    return league


def _require_rescue_stage(stage):
    if stage.league_app != RESCUE_APP_LABEL:
        raise Http404
    return stage


def _is_run_stage(stage):
    return stage.stage_type in RUN_STAGE_TYPES


def _require_run_stage(stage):
    if not _is_run_stage(stage):
        raise Http404
    return stage


def _is_map_stage(stage):
    return stage.stage_type in MAP_STAGE_TYPES


def _require_map_stage(stage):
    if not _is_map_stage(stage):
        raise Http404
    return stage


def _is_maze_stage(stage):
    return stage.stage_type == RESCUE_STAGE_TYPE_MAZE


def _is_technical_challenge_stage(stage):
    return stage.stage_type == RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE


def _tournament_names(model, stage, **filters):
    """Names of ``stage``'s tournament-wide rounds or fields (``model``)."""
    return list(
        model.objects.filter(tournament=stage.league.tournament_id, **filters).values_list(
            "name", flat=True
        )
    )
