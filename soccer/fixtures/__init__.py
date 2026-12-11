"""Fixture generators: ``generate_fixtures`` dispatches on ``stage.stage_type``."""

from functools import partial

from soccer.fixtures.edits import EditReview, FixtureEdits, review
from soccer.fixtures.errors import FixtureGenerationError
from soccer.fixtures.fill_checks import FillNeedsConfirmation
from soccer.fixtures.proposal import (
    FixtureProposal,
    StaleProposal,
    check_fingerprint,
    load_roster,
)
from soccer.fixtures.resolve import resolve_downstream_placeholders
from soccer.fixtures.round_robin import generate_round_robin, plan_round_robin
from soccer.fixtures.single_elim import (
    generate_single_elim,
    plan_knockout,
    plan_single_elim,
    propose_single_elim,
)
from soccer.fixtures.swiss import (
    DELETED_ROW_COUNT_ATTR,
    GENERATED_MATCH_COUNT_ATTR,
    NEEDS_SLOT_COUNT_ATTR,
    UNASSIGNED_REFEREE_COUNT_ATTR,
    PreviousRoundStatus,
    discard_unpaired_rounds,
    generate_swiss_round,
    plan_swiss_round,
    previous_round_status,
    prior_bye_team_ids,
    regenerable_round,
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


_GENERATORS = {
    STAGE_TYPE_ROUND_ROBIN: generate_round_robin,
    STAGE_TYPE_SWISS: generate_swiss_round,
    STAGE_TYPE_SINGLE_ELIM: generate_single_elim,
}
_PLANNERS = {
    STAGE_TYPE_ROUND_ROBIN: plan_round_robin,
    STAGE_TYPE_SWISS: plan_swiss_round,
    STAGE_TYPE_SINGLE_ELIM: propose_single_elim,
}


def _for_type(table, stage):
    try:
        return table[stage.stage_type]
    except KeyError:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} has unsupported stage_type={stage.stage_type!r}."
        ) from None


def plan_fixtures(stage, roster=None) -> FixtureProposal:
    """What generating ``stage`` (or its next Swiss round) would create; writes nothing."""
    config = getattr(stage, "soccer_config", None)
    if config is None:
        raise FixtureGenerationError(f"Stage {stage.name!r} has no SoccerStageConfig.")
    return _for_type(_PLANNERS, stage)(stage, config, roster)


def review_fixtures(stage, edits=None, *, regenerate=False):
    """The plan with ``edits`` applied (``EditReview``); writes nothing.

    ``regenerate``: the latest Swiss round paired again (``plan_swiss_round``).
    """
    config = getattr(stage, "soccer_config", None)
    if config is None:
        raise FixtureGenerationError(f"Stage {stage.name!r} has no SoccerStageConfig.")
    planner = (
        partial(plan_swiss_round, regenerate=True) if regenerate else _for_type(_PLANNERS, stage)
    )
    return review(stage, config, planner, load_roster(stage), edits)


def generate_fixtures(stage, *, actor=None, fingerprint=None, edits=None, confirmed_kinds=None):
    """Returns ``list[Match]`` for RR / SE and a ``StageRound`` for Swiss.

    ``fingerprint`` (from a shown preview) makes the commit refuse with ``StaleProposal``
    when the stage changed since; ``None`` commits whatever the stage plans now.
    ``confirmed_kinds`` (a set, possibly empty) turns on the checks of planned rows being
    filled: a problem whose kind is not in it raises ``FillNeedsConfirmation``.
    """
    generator = _for_type(_GENERATORS, stage)
    return generator(
        stage,
        actor=actor,
        fingerprint=fingerprint,
        edits=edits,
        confirmed_kinds=confirmed_kinds,
    )


commit_proposal = generate_fixtures


def first_message_of(exc):
    msgs = getattr(exc, "messages", None)
    return msgs[0] if msgs else str(exc)


__all__ = [
    "DELETED_ROW_COUNT_ATTR",
    "GENERATED_MATCH_COUNT_ATTR",
    "NEEDS_SLOT_COUNT_ATTR",
    "UNASSIGNED_REFEREE_COUNT_ATTR",
    "EditReview",
    "FillNeedsConfirmation",
    "FixtureEdits",
    "FixtureGenerationError",
    "FixtureProposal",
    "PreviousRoundStatus",
    "StaleProposal",
    "check_fingerprint",
    "commit_proposal",
    "discard_unpaired_rounds",
    "first_message_of",
    "generate_fixtures",
    "generate_round_robin",
    "generate_single_elim",
    "generate_swiss_round",
    "load_roster",
    "plan_fixtures",
    "plan_round_robin",
    "plan_single_elim",
    "plan_swiss_round",
    "predict_single_elim_specs",
    "previous_round_status",
    "prior_bye_team_ids",
    "propose_single_elim",
    "regenerable_round",
    "resolve_downstream_placeholders",
    "review_fixtures",
    "select_bye",
]
