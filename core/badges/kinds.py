"""Badge kinds: the seed, the lookups and the delete rule.

A kind is a tournament-local row (``BadgeKind``) keyed like a team contact kind: a badge names it
by ``key``, so the host can rename it, recolour it or give it artwork without touching anything
else. ``ensure`` seeds the four built-in kinds; it runs when a tournament is created and on the
POST paths that change kinds. Reading never writes.
"""

from __future__ import annotations

from dataclasses import dataclass

from auditlog.models import LogEntry
from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils.text import slugify

from core.activity.audit import created_changes, log_bulk, not_yet_logged, seed_context
from core.models import BadgeKind, CustomBadge, Tournament


@dataclass(frozen=True)
class Seed:
    key: str
    name: str
    colour: str


COMMITTEE, PARTICIPANT, MENTOR, VOLUNTEER = "committee", "participant", "mentor", "volunteer"

#: In display order. The roster maps onto these keys (``core.views.badges``), so they are built
#: in: they can be renamed and restyled, not deleted.
SEED = (
    Seed(COMMITTEE, "Committee member", "#b3261e"),
    Seed(PARTICIPANT, "Participant", "#1f6fb2"),
    Seed(MENTOR, "Mentor", "#2e7d32"),
    Seed(VOLUNTEER, "Volunteer", "#e0a100"),
)


def seed_rows(tournament_id: int) -> list[BadgeKind]:
    return [
        BadgeKind(
            tournament_id=tournament_id,
            key=s.key,
            name=s.name,
            colour=s.colour,
            order=i * 10,
            built_in=True,
        )
        for i, s in enumerate(SEED)
    ]


def ensure(tournament) -> None:
    """Give the tournament its seeded kinds when it has none; never touches existing rows.

    A write. Each seeded row gets its own CREATE entry, marked as a seed (``source: system``)."""
    if BadgeKind.objects.filter(tournament=tournament).exists():
        return
    with transaction.atomic(), seed_context("badge_kinds"):
        BadgeKind.objects.bulk_create(seed_rows(tournament.pk), ignore_conflicts=True)
        log_bulk(
            not_yet_logged(BadgeKind.objects.filter(tournament=tournament)),
            action=LogEntry.Action.CREATE,
            actor=None,
            changes_for=created_changes,
        )


def kinds_of(tournament, *, artwork=False) -> list[BadgeKind]:
    """The tournament's kinds in order; their artwork only when asked for (it can be large).
    A tournament with no stored rows (one made outside the app) is shown the seed as unsaved
    rows, which ``ensure`` stores."""
    rows = BadgeKind.objects.filter(tournament=tournament)
    rows = list(rows if artwork else rows.defer("artwork"))
    return rows or seed_rows(tournament.pk)


def by_key(tournament, *, artwork=False) -> dict[str, BadgeKind]:
    return {kind.key: kind for kind in kinds_of(tournament, artwork=artwork)}


def in_use(kind: BadgeKind) -> int:
    """Other badges of this kind. Roster badges only use the built-in kinds."""
    return CustomBadge.objects.filter(tournament_id=kind.tournament_id, kind=kind.key).count()


def new_key(tournament, name: str) -> str:
    taken = set(BadgeKind.objects.filter(tournament=tournament).values_list("key", flat=True))
    base = (slugify(name).replace("-", "_") or "kind")[:36]
    key, n = base, 2
    while key in taken:
        key = f"{base}_{n}"
        n += 1
    return key


def next_order(tournament) -> int:
    return max((k.order for k in kinds_of(tournament)), default=0) + 10


@receiver(post_save, sender=Tournament, dispatch_uid="core.badges.kinds.seed")
def _seed_new_tournament(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        ensure(instance)
