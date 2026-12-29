"""Badge kinds: the seed, the lookups and the delete rule."""

from __future__ import annotations

from dataclasses import dataclass

from django.db.models.signals import post_save
from django.dispatch import receiver

from core.models import BadgeKind, CustomBadge, Tournament
from core.seeded_vocab import ensure_seeded, unique_slug


@dataclass(frozen=True)
class Seed:
    key: str
    name: str
    colour: str


COMMITTEE, PARTICIPANT, MENTOR, VOLUNTEER = "committee", "participant", "mentor", "volunteer"

#: In display order. Built in: can be renamed and restyled, not deleted.
#: The names are stored, so they stay English.
SEED = (
    Seed(COMMITTEE, "Committee member", "#b3261e"),  # not translated
    Seed(PARTICIPANT, "Participant", "#1f6fb2"),  # not translated
    Seed(MENTOR, "Mentor", "#2e7d32"),  # not translated
    Seed(VOLUNTEER, "Volunteer", "#e0a100"),  # not translated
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
    """Give the tournament its seeded kinds when it has none; never touches existing rows."""
    ensure_seeded(BadgeKind, tournament, seed_rows, "badge_kinds")


def kinds_of(tournament) -> list[BadgeKind]:
    return list(BadgeKind.objects.filter(tournament=tournament)) or seed_rows(tournament.pk)


def by_key(tournament) -> dict[str, BadgeKind]:
    return {kind.key: kind for kind in kinds_of(tournament)}


def in_use(kind: BadgeKind) -> int:
    return CustomBadge.objects.filter(tournament_id=kind.tournament_id, kind=kind.key).count()


def new_key(tournament, name: str) -> str:
    taken = set(BadgeKind.objects.filter(tournament=tournament).values_list("key", flat=True))
    return unique_slug(name, taken, max_length=40, fallback="kind", sep="_")


def next_order(tournament) -> int:
    return max((k.order for k in kinds_of(tournament)), default=0) + 10


@receiver(post_save, sender=Tournament, dispatch_uid="core.badges.kinds.seed")
def _seed_new_tournament(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        ensure(instance)
