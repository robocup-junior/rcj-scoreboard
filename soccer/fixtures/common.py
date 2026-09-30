"""Helpers shared by the round-robin / Swiss / single-elim generators."""

from contextlib import contextmanager, nullcontext

from auditlog.context import auditlog_value, set_extra_data
from django.db.models import F
from django.utils import timezone

from core.models import Stage, StageEntry
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import (
    _SOCCER_TYPE_FIELD,
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)

_TYPE_LABEL = {
    STAGE_TYPE_ROUND_ROBIN: "round-robin",
    STAGE_TYPE_SWISS: "Swiss",
    STAGE_TYPE_SINGLE_ELIM: "single-elim",
}


@contextmanager
def audit_context(**extra):
    """auditlog ``set_extra_data`` layered on the active context, which is restored on exit.

    auditlog's own context managers replace the request's context (dropping its remote
    address) and never restore it, stranding the middleware's ``pre_save`` receiver.
    A nested ``additional_data`` merges into the outer one. The context's value replaces
    any ``additional_data=`` passed to ``log_create``, so explicit markers go through here.
    """
    outer = auditlog_value.get(None)
    inherited = {k: v for k, v in (outer or {}).items() if k != "signal_duid"}
    if "additional_data" in extra and inherited.get("additional_data"):
        extra["additional_data"] = {**inherited["additional_data"], **extra["additional_data"]}
    reset = auditlog_value.set(outer)
    try:
        with set_extra_data({**inherited, **extra}):
            yield
    finally:
        auditlog_value.reset(reset)


def actor_context(actor):
    """``audit_context`` attributing writes to ``actor`` when given, else a no-op context."""
    return nullcontext() if actor is None else audit_context(actor=actor)


def lock_stage(stage, stage_type, *, supported=None, lock_parents=()):
    """Re-read ``stage`` under a row lock; return ``(stage, config)`` after type/config checks.

    Lock targets are explicit via ``of=``: PostgreSQL refuses FOR UPDATE on the nullable
    side of an outer join. ``lock_parents`` also locks the named inner-joined ancestors.
    """
    locked = (
        Stage.objects.select_for_update(of=("self", *lock_parents))
        .select_related("league__tournament")
        .get(pk=stage.pk)
    )
    if locked.stage_type != stage_type:
        raise FixtureGenerationError(
            f"Stage {locked.name!r} is not a {_TYPE_LABEL[stage_type]} stage "
            f"(stage_type={locked.stage_type!r})."
        )
    config = getattr(locked, "soccer_config", None)
    if config is None:
        raise FixtureGenerationError(f"Stage {locked.name!r} has no SoccerStageConfig.")
    field = _SOCCER_TYPE_FIELD[stage_type]
    value = getattr(config, field)
    if value is None:
        raise FixtureGenerationError(
            f"SoccerStageConfig for stage {locked.name!r} has no {field} value despite "
            f"stage_type={stage_type} — the row bypassed clean() (check for a stray "
            f".update() on this row)."
        )
    if supported is not None and value not in supported:
        raise FixtureGenerationError(
            f"SoccerStageConfig for stage {locked.name!r} has {field}={value}, "
            f"not in {sorted(supported)}."
        )
    return locked, config


def assert_no_existing_matches(stage):
    count = Match.objects.filter(stage=stage).count()
    if count:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} already has {count} match(es); refusing to re-generate."
        )


def active_entries_by_seed(stage, *, group_first=False, for_update=False):
    """Active entries ordered by seed (NULL seeds last, then id)."""
    qs = stage.entries.filter(status=StageEntry.Status.ACTIVE)
    if for_update:
        qs = qs.select_for_update().select_related("team")
    order = [F("seed").asc(nulls_last=True), "id"]
    return qs.order_by(*(["group", *order] if group_first else order))


def freeze_active_entries(stage):
    stage.entries.filter(status=StageEntry.Status.ACTIVE, frozen_at__isnull=True).update(
        frozen_at=timezone.now()
    )


def group_sort_key(group):
    """``None`` group first, then numeric groups ascending."""
    return (0, 0) if group is None else (1, group)
