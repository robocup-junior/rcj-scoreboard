"""Round-robin (Berger tables) fixture generator — spec §7.1, issue #20."""

from __future__ import annotations

import logging

from django.db.models import Case, IntegerField, Value, When

from core.models import StageEntry
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import STAGE_TYPE_ROUND_ROBIN, Match

logger = logging.getLogger(__name__)


def generate_round_robin(stage, *, actor=None):
    """Generate round-robin fixtures for ``stage``.

    See ``docs/superpowers/specs/2026-04-20-round-robin-fixtures-design.md``.
    """
    _assert_stage_type_is_rr(stage)
    _config = _assert_rr_config(stage)
    _assert_no_existing_matches(stage)
    groups = _active_entries_by_group(stage)
    _assert_all_groups_non_empty(stage, groups)
    raise NotImplementedError  # pairing + persistence land in later tasks


def _assert_stage_type_is_rr(stage):
    if stage.stage_type != STAGE_TYPE_ROUND_ROBIN:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} is not a round-robin stage (stage_type={stage.stage_type!r})."
        )


def _assert_rr_config(stage):
    config = getattr(stage, "soccer_config", None)
    if config is None:
        raise FixtureGenerationError(f"Stage {stage.name!r} has no SoccerStageConfig.")
    if config.rr_legs is None:
        # Reachable only via raw .update() / bypassed clean() that leaves
        # stage_type=round_robin but swiss_rounds or se_bracket_size set
        # on the config. Last-line-of-defence guard.
        raise FixtureGenerationError(
            f"SoccerStageConfig for stage {stage.name!r} has no rr_legs value."
        )
    return config


def _assert_no_existing_matches(stage):
    count = Match.objects.filter(stage=stage).count()
    if count:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} already has {count} match(es); refusing to re-generate."
        )


def _active_entries_by_group(stage):
    """Return ``{group_key: [StageEntry, ...]}`` covering every group
    that has *any* (active or not) entry in the stage.

    Empty active lists for a declared group stay in the dict so the
    guard can fire on "group exists but has no active entries"
    (withdrawn-only groups). Ungrouped stages produce a single
    ``None`` key.
    """
    declared_groups = list(
        stage.entries.values_list("group", flat=True).distinct().order_by("group")
    )
    qs = (
        stage.entries.filter(status=StageEntry.Status.ACTIVE)
        .annotate(
            _seed_null=Case(
                When(seed__isnull=True, then=Value(1)),
                default=Value(0),
                output_field=IntegerField(),
            )
        )
        .order_by("group", "_seed_null", "seed", "id")
    )
    buckets: dict = {g: [] for g in declared_groups}
    for entry in qs:
        buckets[entry.group].append(entry)
    return buckets


def _assert_all_groups_non_empty(stage, groups):
    for group, entries in groups.items():
        if not entries:
            raise FixtureGenerationError(
                f"Stage {stage.name!r} group {group} has no active StageEntry."
            )
