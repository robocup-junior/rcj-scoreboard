"""What the round-robin, Swiss and single-elim generators share: the refusal, the stage lock."""

from contextlib import nullcontext

from django.core.exceptions import ValidationError
from django.db.models import F, Value
from django.db.models.functions import Greatest
from django.utils import timezone

from core.activity.audit import audit_context, log_updated, updated_changes
from core.archive import TournamentArchived, lock_tournament
from core.models import Stage, StageEntry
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


class FixtureGenerationError(ValidationError):
    """Fixture generation refused; the message is for the host."""


class DependentAlreadyPlayed(FixtureGenerationError):
    """A played match should get other teams from its feeder; the ones still to play got theirs."""


def actor_context(actor):
    """``audit_context`` attributing writes to ``actor`` when given, else a no-op context.

    Unlike auditlog's ``set_actor`` it keeps the request's address and outer markers.
    """
    return nullcontext() if actor is None else audit_context(actor=actor)


def lock_stage(stage, stage_type):
    """Re-read ``stage`` under a row lock; return ``(stage, config)`` after type/config checks.

    The tournament row is locked first, as every writer that locks it does, and an
    archive that committed after the view's check refuses. The league row is locked
    with the stage: its abbreviation is in the codes of the matches. Lock targets are explicit
    via ``of=``: PostgreSQL refuses FOR UPDATE on the nullable side of an outer join.
    """
    try:
        lock_tournament(stage.league.tournament_id)
    except TournamentArchived as exc:
        raise FixtureGenerationError(str(exc)) from exc
    locked = (
        Stage.objects.select_for_update(of=("self", "league"))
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
    if getattr(config, field) is None:
        raise FixtureGenerationError(
            f"SoccerStageConfig for stage {locked.name!r} has no {field} value despite "
            f"stage_type={stage_type} — the row bypassed clean() (check for a stray "
            f".update() on this row)."
        )
    return locked, config


def assert_no_existing_matches(stage):
    count = Match.objects.filter(stage=stage).count()
    if count:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} already has {count} match(es); refusing to re-generate."
        )


def freeze_active_entries(stage):
    """Stamp ``frozen_at`` on the stage's active entries; the audit actor comes from the context."""
    entries = stage.entries.filter(status=StageEntry.Status.ACTIVE, frozen_at__isnull=True)
    to_freeze = list(entries)
    now = timezone.now()
    # Greatest: a clock that stepped back since the entries were added must not break the
    # frozen_at >= entered_at CHECK.
    entries.update(frozen_at=Greatest(Value(now), F("entered_at")))
    log_updated(
        to_freeze,
        changes_for=lambda entry: updated_changes(entry, frozen_at=max(now, entry.entered_at)),
    )


def group_sort_key(group):
    """``None`` group first, then numeric groups ascending."""
    return (0, 0) if group is None else (1, group)
