"""Cross-format fixture helpers (shared by RR / Swiss / SE).

These bits of infrastructure are not Berger-specific — Swiss (#22)
and SE (#23) will want identical behaviour for actor attribution,
freezing participants, and sorting groups. Keep them here so the
format modules stay focused on pairing logic.
"""

from contextlib import nullcontext

from auditlog.context import set_actor
from django.utils import timezone

from core.models import StageEntry
from soccer.fixtures.errors import FixtureGenerationError
from soccer.models import Match


def actor_context(actor):
    """Return an auditlog ``set_actor`` context when ``actor`` is not None;
    otherwise a no-op ``nullcontext``.

    Lets the caller keep a flat ``with`` stack regardless of whether
    attribution is wanted for this call (admin-driven → real actor;
    programmatic → ``None``).
    """
    if actor is None:
        return nullcontext()
    return set_actor(actor)


def freeze_active_entries(stage):
    """Stamp ``frozen_at`` on active entries whose timestamp is null.

    Filter on ``frozen_at IS NULL`` so a re-run (future auto-seed)
    can't stomp older timestamps. Withdrawn / advanced / eliminated
    entries are left alone — ``frozen_at`` tracks when fixture-bearing
    participation was locked in.
    """
    stage.entries.filter(
        status=StageEntry.Status.ACTIVE,
        frozen_at__isnull=True,
    ).update(frozen_at=timezone.now())


def assert_no_existing_matches(stage):
    """Refuse to generate fixtures into a stage that already has matches.

    Every generator is create-only: re-running one over existing rows
    would duplicate fixtures rather than reconcile them.
    """
    count = Match.objects.filter(stage=stage).count()
    if count:
        raise FixtureGenerationError(
            f"Stage {stage.name!r} already has {count} match(es); refusing to re-generate."
        )


def group_sort_key(group):
    """``None`` sorts first; numeric groups after it, ascending.

    Matches the round-first interleaving example in spec §7.
    """
    return (0, 0) if group is None else (1, group)
