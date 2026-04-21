"""Single-elim (seeded bracket) fixture generator — spec §7.3, issue #23.

See ``docs/superpowers/specs/2026-04-21-single-elim-fixture-generator-design.md``.
"""

from __future__ import annotations

from django.db import transaction
from django.db.models import Case, IntegerField, Value, When

from core.models import Stage, StageEntry
from soccer.fixtures.common import actor_context
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match


def generate_single_elim(stage, *, actor=None):
    """Generate single-elim fixtures for ``stage``.

    See the design doc for the full flow. Runs inside a single
    ``transaction.atomic()`` block with ``SELECT FOR UPDATE`` on the
    Stage row — concurrent generators serialise here (real guarantee
    on PostgreSQL; documented no-op on SQLite).
    """
    with transaction.atomic(), actor_context(actor):
        locked_stage = (
            Stage.objects.select_for_update()
            .select_related("league", "league__tournament")
            .get(pk=stage.pk)
        )
        _assert_stage_type_is_se(locked_stage)
        config = _assert_se_config(locked_stage)
        _assert_no_existing_matches(locked_stage)

        entries = _active_entries_ordered(locked_stage)
        bracket_size = config.se_bracket_size
        _assert_team_count_in_range(len(entries), bracket_size)
        return []


def _assert_stage_type_is_se(stage):
    if stage.stage_type != STAGE_TYPE_SINGLE_ELIM:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} is not a single-elim stage (stage_type={stage.stage_type!r})."
        )


def _assert_se_config(stage):
    config = getattr(stage, "soccer_config", None)
    if config is None:
        raise FixtureGenerationError(f"Stage {stage.name!r} has no SoccerStageConfig.")
    if config.se_bracket_size is None:
        raise FixtureGenerationError(
            f"SoccerStageConfig for stage {stage.name!r} has no se_bracket_size value "
            f"despite stage_type=single_elim — the row bypassed clean() "
            f"(check for a stray .update() that set rr_legs or swiss_rounds)."
        )
    return config


def _assert_no_existing_matches(stage):
    count = Match.objects.filter(stage=stage).count()
    if count:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} already has {count} match(es); refusing to re-generate."
        )


def _assert_team_count_in_range(t, bracket_size):
    if t == 0:
        raise FixtureGenerationError("Stage has no active StageEntry rows; add participants first.")
    if t == 1:
        raise FixtureGenerationError(
            "Single-elim stage needs at least 2 teams; a 1-team bracket is degenerate."
        )
    if t > bracket_size:
        raise FixtureGenerationError(
            f"Stage has {t} teams but bracket size is {bracket_size}; "
            f"widen se_bracket_size or withdraw teams before generating."
        )


def _round_labels(round_size):
    """Return the ``label`` string for each match in a round of
    ``round_size`` teams.

    Naming convention (spec §2.1):
      - round_size=2  → ["F"]                 (final)
      - round_size=4  → ["SF1", "SF2"]        (semi-finals)
      - round_size=8  → ["QF1".."QF4"]        (quarter-finals)
      - round_size>=16 → ["R{N}:1".."R{N}:{N/2}"] (sized)
    """
    count = round_size // 2
    if round_size == 2:
        return ["F"]
    if round_size == 4:
        return [f"SF{i}" for i in range(1, count + 1)]
    if round_size == 8:
        return [f"QF{i}" for i in range(1, count + 1)]
    return [f"R{round_size}:{i}" for i in range(1, count + 1)]


def _active_entries_ordered(stage):
    """Return active StageEntry rows ordered 1..T by (seed IS NULL, seed, id).

    Mirrors round-robin's ordering so manual ties fall back deterministically
    to id.
    """
    return list(
        stage.entries.filter(status=StageEntry.Status.ACTIVE)
        .annotate(
            _seed_null=Case(
                When(seed__isnull=True, then=Value(1)),
                default=Value(0),
                output_field=IntegerField(),
            )
        )
        .order_by("_seed_null", "seed", "id")
    )
