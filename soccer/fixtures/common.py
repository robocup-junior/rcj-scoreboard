"""Cross-format fixture helpers (shared by RR / Swiss / SE).

These bits of infrastructure are not Berger-specific — Swiss (#22)
and SE (#23) will want identical behaviour for actor attribution,
freezing participants, and sorting groups. Keep them here so the
format modules stay focused on pairing logic.
"""

from contextlib import nullcontext

from auditlog.context import set_actor
from django.db.models import Case, IntegerField, Value, When
from django.utils import timezone

from core.models import StageEntry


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


def group_sort_key(group):
    """``None`` sorts first; numeric groups after it, ascending.

    Matches the round-first interleaving example in spec §7.
    """
    return (0, 0) if group is None else (1, group)


def active_entries_by_group(stage):
    """Return ``{group_key: [StageEntry, ...]}`` covering every group
    that has *any* (active or not) entry in the stage.

    Empty active lists for a declared group stay in the dict so the
    guard can fire on "group exists but has no active entries"
    (withdrawn-only groups). Ungrouped stages produce a single
    ``None`` key. Entries within a group are ordered by
    ``(seed IS NULL, seed, id)``.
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
