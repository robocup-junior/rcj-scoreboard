"""Swiss fixture generator — spec §7.2, issue #22.

Generates one round at a time: standings → bye (odd N) → DFS-paired
remainder. The hard no-rematch invariant is enforced by the played-pairs
set; a dead end raises ``FixtureGenerationError`` — there is no silent
rematch fallback.

See ``docs/superpowers/specs/2026-04-21-swiss-fixture-generator-design.md``.
"""

from __future__ import annotations

import logging

from django.db import transaction

from core.models import Stage, StageEntry, StageRound
from soccer.fixtures.common import actor_context
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_SWISS, Match

logger = logging.getLogger(__name__)


def generate_swiss_round(stage, *, actor=None) -> StageRound:
    """Generate the next Swiss round for ``stage``.

    See the design doc for the full flow. All reads and writes happen
    inside a single ``transaction.atomic()`` block that starts with a
    row-level lock on the ``Stage``; concurrent generators serialise.

    Returns the freshly-created ``StageRound``. Raises
    ``FixtureGenerationError`` on any guard failure or when the round
    cannot be paired without rematches (hard no-rematch invariant).
    """
    with transaction.atomic(), actor_context(actor):
        locked_stage = (
            Stage.objects.select_for_update()
            .select_related("soccer_config", "league")
            .get(pk=stage.pk)
        )
        _assert_stage_type_is_swiss(locked_stage)
        config = _assert_swiss_config(locked_stage)
        next_index = _assert_under_max_rounds(locked_stage, config)
        _assert_previous_round_complete(locked_stage, next_index)
        _assert_enough_active_entries(locked_stage)

        # Next tasks will add: standings → bye → DFS pairing → persist.
        raise FixtureGenerationError(
            f"Swiss generator for stage {locked_stage.name!r} "
            f"round {next_index}: not yet implemented."
        )


def _assert_stage_type_is_swiss(stage):
    if stage.stage_type != STAGE_TYPE_SWISS:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} is not a Swiss stage (stage_type={stage.stage_type!r})."
        )


def _assert_swiss_config(stage):
    config = getattr(stage, "soccer_config", None)
    if config is None:
        raise FixtureGenerationError(f"Stage {stage.name!r} has no SoccerStageConfig.")
    if config.swiss_rounds is None:
        raise FixtureGenerationError(
            f"SoccerStageConfig for stage {stage.name!r} has no swiss_rounds value "
            f"despite stage_type=swiss — the row bypassed clean() "
            f"(check for a stray .update() that set rr_legs or "
            f"se_bracket_size on this row)."
        )
    return config


def _assert_under_max_rounds(stage, config):
    """Return the 1-based index of the round about to be generated.

    Raises if the stage already has ``swiss_rounds`` rounds.
    """
    last = (
        StageRound.objects.filter(stage=stage)
        .order_by("-index")
        .values_list("index", flat=True)
        .first()
    )
    next_index = (last or 0) + 1
    if next_index > config.swiss_rounds:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} already has {config.swiss_rounds} "
            f"round(s) generated (the configured maximum)."
        )
    return next_index


def _assert_previous_round_complete(stage, next_index):
    """Refuse if any match in the most recent round is still SCHEDULED.

    Acceptable prior-round statuses: completed / forfeited /
    withdrawn_forfeit / cancelled.
    """
    if next_index <= 1:
        return
    prev = StageRound.objects.filter(stage=stage, index=next_index - 1).first()
    if prev is None:
        return
    unplayed = prev.matches.filter(status=Match.Status.SCHEDULED).count()
    if unplayed:
        raise FixtureGenerationError(
            f"Cannot generate round {next_index}: round {next_index - 1} "
            f"has {unplayed} unplayed match(es). Finish (or cancel) them first."
        )


def _assert_enough_active_entries(stage):
    n = stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
    if n < 2:
        raise FixtureGenerationError(f"Swiss needs at least 2 active entries, stage has {n}.")
