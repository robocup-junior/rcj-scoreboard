"""Generating a stage's fixtures: what the stage would get, and the locked commit that writes it.

Each stage type brings a planner (a pure read that returns a ``FixtureProposal``); reviewing hand
edits, locking, writing and freezing the teams is the same for all of them.
"""

import logging
from collections.abc import Callable
from functools import partial
from typing import NamedTuple

from django.db import transaction

from soccer.fixtures.common import (
    FixtureGenerationError,
    actor_context,
    assert_no_existing_matches,
    lock_stage,
)
from soccer.fixtures.edits import EditReview, FixtureEdits, commit_review, review
from soccer.fixtures.proposal import FixtureProposal, Generated, load_roster
from soccer.fixtures.round_robin import plan_round_robin
from soccer.fixtures.single_elim import lock_planned_rows, propose_single_elim
from soccer.fixtures.swiss import finish_round, plan_swiss_round
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS

logger = logging.getLogger(__name__)


class Format(NamedTuple):
    plan: Callable[..., FixtureProposal]
    #: Refuses a stage whose matches the plan does not expect, locking the ones it fills.
    check_existing: Callable = lambda stage: None
    finish: Callable = lambda proposal, round_: None


FORMATS = {
    STAGE_TYPE_ROUND_ROBIN: Format(plan_round_robin, assert_no_existing_matches),
    # Round by round: the planner itself refuses a round that cannot follow.
    STAGE_TYPE_SWISS: Format(plan_swiss_round, finish=finish_round),
    STAGE_TYPE_SINGLE_ELIM: Format(propose_single_elim, lock_planned_rows),
}


def _format_of(stage) -> Format:
    try:
        return FORMATS[stage.stage_type]
    except KeyError:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} has unsupported stage_type={stage.stage_type!r}."
        ) from None


def review_fixtures(stage, edits: FixtureEdits | None = None) -> EditReview:
    """What generating ``stage`` (or its next Swiss round) would create, with ``edits`` applied;
    writes nothing."""
    config = getattr(stage, "soccer_config", None)
    if config is None:
        raise FixtureGenerationError(f"Stage {stage.name!r} has no SoccerStageConfig.")
    return review(stage, config, _format_of(stage).plan, load_roster(stage), edits)


def generate_fixtures(
    stage, *, actor=None, fingerprint=None, edits=None, confirmed_kinds=None, keep_planned=False
) -> Generated:
    """Write the fixtures of ``stage`` (the next round of a Swiss stage) and freeze its teams.

    Rows planned ahead are filled instead of created: they keep their time, table and
    referees, and the ones the teams no longer need are deleted.

    ``fingerprint`` (from a shown preview) makes the commit refuse with ``StaleProposal``
    when the stage changed since; ``None`` commits whatever the stage plans now.
    ``confirmed_kinds`` (a set, possibly empty) turns on the checks of planned rows being
    filled: a problem whose kind is not in it raises ``FillNeedsConfirmation``.
    ``keep_planned`` is for the automatic Swiss pairing, which nobody previews: planned rows left
    over are cancelled, not deleted, and no referee is unassigned.
    """
    plan, check_existing, finish = _format_of(stage)
    if keep_planned:
        plan = partial(plan, keep_planned=True)
    with transaction.atomic(), actor_context(actor):
        stage, config = lock_stage(stage, stage.stage_type)
        check_existing(stage)
        # Entries are locked too: admin paths that re-point a team do not take the Stage lock.
        result = review(stage, config, plan, load_roster(stage, for_update=True), edits)
        written = commit_review(stage, result, edits, fingerprint, confirmed_kinds)
        finish(result.proposal, written.round)
    logger.info(
        "Fixtures generated: stage=%s (pk=%s) type=%s teams=%d matches=%d deleted=%d changed=%d "
        "actor=%s",
        stage.name,
        stage.pk,
        stage.stage_type,
        len(result.proposal.roster),
        len(written),
        len(written.deleted),
        len(written.changed),
        getattr(actor, "username", None),
    )
    return written
