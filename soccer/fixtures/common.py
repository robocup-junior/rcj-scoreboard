"""Helpers shared by the round-robin / Swiss / single-elim generators."""

from contextlib import nullcontext

from auditlog.models import LogEntry
from django.core.exceptions import ValidationError
from django.db.models import F, Value
from django.db.models.functions import Greatest
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

from core.activity.audit import audit_context, log_bulk, updated_changes
from core.archive import TournamentArchived, lock_tournament
from core.models import Stage, StageEntry
from soccer.models import (
    _SOCCER_TYPE_FIELD,
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)


class FixtureGenerationError(ValidationError):
    """Raised when fixtures cannot be generated for a stage."""


_WRONG_TYPE = {
    STAGE_TYPE_ROUND_ROBIN: gettext_lazy(
        "Stage %(stage)s is not a round-robin stage (stage_type=%(type)s)."
    ),
    STAGE_TYPE_SWISS: gettext_lazy("Stage %(stage)s is not a Swiss stage (stage_type=%(type)s)."),
    STAGE_TYPE_SINGLE_ELIM: gettext_lazy(
        "Stage %(stage)s is not a single-elim stage (stage_type=%(type)s)."
    ),
}


def no_config_message(stage) -> str:
    return _("Stage %(stage)s has no SoccerStageConfig.") % {"stage": repr(stage.name)}


def actor_context(actor):
    """``audit_context`` attributing writes to ``actor`` when given, else a no-op context.

    Unlike auditlog's ``set_actor`` it keeps the request's address and outer markers.
    """
    return nullcontext() if actor is None else audit_context(actor=actor)


def lock_stage(stage, stage_type, *, supported=None, lock_parents=()):
    """Re-read ``stage`` under a row lock; return ``(stage, config)`` after type/config checks.

    The tournament row is locked first, as every writer that locks it does, and an
    archive that committed after the view's check refuses (#213).
    Lock targets are explicit via ``of=``: PostgreSQL refuses FOR UPDATE on the nullable
    side of an outer join. ``lock_parents`` also locks the named inner-joined ancestors.
    """
    try:
        lock_tournament(stage.league.tournament_id)
    except TournamentArchived as exc:
        raise FixtureGenerationError(str(exc)) from exc
    locked = (
        Stage.objects.select_for_update(of=("self", *lock_parents))
        .select_related("league__tournament")
        .get(pk=stage.pk)
    )
    if locked.stage_type != stage_type:
        raise FixtureGenerationError(
            _WRONG_TYPE[stage_type] % {"stage": repr(locked.name), "type": repr(locked.stage_type)}
        )
    config = getattr(locked, "soccer_config", None)
    if config is None:
        raise FixtureGenerationError(no_config_message(locked))
    field = _SOCCER_TYPE_FIELD[stage_type]
    value = getattr(config, field)
    if value is None:
        raise FixtureGenerationError(
            _(
                "SoccerStageConfig for stage %(stage)s has no %(field)s value despite "
                "stage_type=%(type)s — the row bypassed clean() (check for a stray "
                ".update() on this row)."
            )
            % {"stage": repr(locked.name), "field": field, "type": stage_type}
        )
    if supported is not None and value not in supported:
        raise FixtureGenerationError(
            _("SoccerStageConfig for stage %(stage)s has %(setting)s, not in %(allowed)s.")
            % {
                "stage": repr(locked.name),
                "setting": f"{field}={value}",
                "allowed": sorted(supported),
            }
        )
    return locked, config


def assert_no_existing_matches(stage):
    count = Match.objects.filter(stage=stage).count()
    if count:
        raise FixtureGenerationError(
            _("Stage %(stage)s already has %(count)s match(es); refusing to re-generate.")
            % {"stage": repr(stage.name), "count": count}
        )


def active_entries_by_seed(stage, *, group_first=False, for_update=False):
    """Active entries ordered by seed (NULL seeds last, then id)."""
    qs = stage.entries.filter(status=StageEntry.Status.ACTIVE)
    if for_update:
        qs = qs.select_for_update().select_related("team")
    order = [F("seed").asc(nulls_last=True), "id"]
    return qs.order_by(*(["group", *order] if group_first else order))


def freeze_active_entries(stage):
    """Stamp ``frozen_at`` on the stage's active entries; the audit actor comes from the context."""
    entries = stage.entries.filter(status=StageEntry.Status.ACTIVE, frozen_at__isnull=True)
    to_freeze = list(entries)
    now = timezone.now()
    # Greatest: a clock that stepped back since the entries were added must not break the
    # frozen_at >= entered_at CHECK.
    entries.update(frozen_at=Greatest(Value(now), F("entered_at")))
    log_bulk(
        to_freeze,
        action=LogEntry.Action.UPDATE,
        changes_for=lambda entry: updated_changes(entry, frozen_at=max(now, entry.entered_at)),
    )


def group_sort_key(group):
    """``None`` group first, then numeric groups ascending."""
    return (0, 0) if group is None else (1, group)
