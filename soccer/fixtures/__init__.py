"""Fixture generators: ``generate_fixtures`` dispatches on ``stage.stage_type``."""

from soccer.fixtures.errors import FixtureGenerationError
from soccer.fixtures.resolve import resolve_downstream_placeholders
from soccer.fixtures.round_robin import generate_round_robin
from soccer.fixtures.single_elim import generate_single_elim, plan_knockout
from soccer.fixtures.swiss import (
    DELETED_ROW_COUNT_ATTR,
    GENERATED_MATCH_COUNT_ATTR,
    NEEDS_SLOT_COUNT_ATTR,
    UNASSIGNED_REFEREE_COUNT_ATTR,
    PreviousRoundStatus,
    discard_unpaired_rounds,
    generate_swiss_round,
    previous_round_status,
    prior_bye_team_ids,
    select_bye,
)
from soccer.models import (
    KNOCKOUT_BRACKET,
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
)


def predict_single_elim_specs(*, t, bracket_size, has_bronze, knockout_format=KNOCKOUT_BRACKET):
    """Dry-run the SE planner (no DB) for the fixture-generation preview."""
    return plan_knockout(knockout_format, t=t, bracket_size=bracket_size, has_bronze=has_bronze)


def generate_fixtures(stage, *, actor=None):
    """Returns ``list[Match]`` for RR / SE and a ``StageRound`` for Swiss."""
    generators = {
        STAGE_TYPE_ROUND_ROBIN: generate_round_robin,
        STAGE_TYPE_SWISS: generate_swiss_round,
        STAGE_TYPE_SINGLE_ELIM: generate_single_elim,
    }
    try:
        generator = generators[stage.stage_type]
    except KeyError:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} has unsupported stage_type={stage.stage_type!r}."
        ) from None
    return generator(stage, actor=actor)


def first_message_of(exc):
    msgs = getattr(exc, "messages", None)
    return msgs[0] if msgs else str(exc)


__all__ = [
    "DELETED_ROW_COUNT_ATTR",
    "GENERATED_MATCH_COUNT_ATTR",
    "NEEDS_SLOT_COUNT_ATTR",
    "UNASSIGNED_REFEREE_COUNT_ATTR",
    "FixtureGenerationError",
    "PreviousRoundStatus",
    "discard_unpaired_rounds",
    "first_message_of",
    "generate_fixtures",
    "generate_round_robin",
    "generate_single_elim",
    "generate_swiss_round",
    "predict_single_elim_specs",
    "previous_round_status",
    "prior_bye_team_ids",
    "resolve_downstream_placeholders",
    "select_bye",
]
