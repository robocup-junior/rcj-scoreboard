"""Badge kinds: a badge names a ``BadgeKind`` by its ``key``, so the host can rename it, recolour it
or give it artwork without touching anything else."""

from core.models import BadgeKind, CustomBadge
from core.seeded import SeededList

COMMITTEE, PARTICIPANT, MENTOR, VOLUNTEER = "committee", "participant", "mentor", "volunteer"

#: The roster maps onto these keys (``core.views.badges``), so they are built in: they can be
#: renamed and restyled, not deleted.
SEED = (
    BadgeKind(key=COMMITTEE, name="Committee member", colour="#b3261e", built_in=True),
    BadgeKind(key=PARTICIPANT, name="Participant", colour="#1f6fb2", built_in=True),
    BadgeKind(key=MENTOR, name="Mentor", colour="#2e7d32", built_in=True),
    BadgeKind(key=VOLUNTEER, name="Volunteer", colour="#e0a100", built_in=True),
)
KINDS = SeededList(SEED)
ensure = KINDS.ensure
kinds_of = KINDS.rows
by_key = KINDS.by_key


def in_use(kind: BadgeKind) -> int:
    """Other badges of this kind. Roster badges only use the built-in kinds."""
    return CustomBadge.objects.filter(tournament_id=kind.tournament_id, kind=kind.key).count()
