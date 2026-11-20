"""Tournament permission predicates and composable (unordered) visibility querysets."""

from dataclasses import dataclass

from django.contrib.auth.models import AnonymousUser
from django.db.models import Q, QuerySet

from core.models import (
    League,
    OrganizerRequest,
    RegionAdmin,
    Tournament,
    TournamentMembership,
    User,
)
from core.people import held_permissions
from core.regions import RCJ_REGIONS
from core.roles import (
    REVIEWER_CAPS,
    REVIEWER_ROLES,
    ROLES,
    Cap,
    Role,
)


def _resolve_principal(user_or_token) -> User | None:
    """The active ``User``, or None for anonymous / inactive callers."""
    if user_or_token is None or isinstance(user_or_token, AnonymousUser):
        return None
    if isinstance(user_or_token, User):
        return user_or_token if user_or_token.is_active else None
    # Loud on purpose: an unknown principal type must never be treated as "no access".
    raise NotImplementedError(f"Unsupported principal type {type(user_or_token).__name__}")


def _admin_regions(user):
    return RegionAdmin.objects.filter(user=user).values("region")


def tournaments_visible_to(user_or_token) -> QuerySet[Tournament]:
    """Anonymous callers see public tournaments; any signed-in account sees them all.

    A private tournament is "login required": a signed-in account without a role sees what a
    visitor sees in a public one. Internal pages stay behind capabilities (``staff_snapshot``).
    """
    if _resolve_principal(user_or_token) is None:
        return Tournament.objects.filter(is_public=True)
    return Tournament.objects.all()


def tournaments_editable_by(user_or_token) -> QuerySet[Tournament]:
    user = _resolve_principal(user_or_token)
    if user is None:
        return Tournament.objects.none()
    if user.is_superuser:
        return Tournament.objects.all()
    # Membership is host-only, so any membership grants edit rights.
    member_of = TournamentMembership.objects.filter(user=user).values("tournament")
    return Tournament.objects.filter(Q(region__in=_admin_regions(user)) | Q(pk__in=member_of))


def _is_admin_of(user: User, region: str) -> bool:
    return user.is_superuser or RegionAdmin.objects.filter(user=user, region=region).exists()


def can_create_tournament_in_region(user_or_token, region: str) -> bool:
    """``region`` is a slug from ``core.regions``."""
    user = _resolve_principal(user_or_token)
    return user is not None and _is_admin_of(user, region)


def can_create_tournaments(user_or_token) -> bool:
    """Site admin, or admin of at least one region."""
    user = _resolve_principal(user_or_token)
    return user is not None and (
        user.is_superuser or RegionAdmin.objects.filter(user=user).exists()
    )


def regions_administered_by(user_or_token) -> list[str]:
    """Region slugs the caller may decide requests for (every region for a site admin)."""
    user = _resolve_principal(user_or_token)
    if user is None:
        return []
    if user.is_superuser:
        return [r.slug for r in RCJ_REGIONS]
    return list(_admin_regions(user).values_list("region", flat=True))


def reviewable_requests(user_or_token) -> QuerySet[OrganizerRequest]:
    """Pending organizer requests the caller may approve or decline."""
    return OrganizerRequest.objects.filter(
        status=OrganizerRequest.Status.PENDING,
        region__in=regions_administered_by(user_or_token),
    ).select_related("requester")


# ---------------------------------------------------------------------------
# Capabilities (core.roles): the guard every staff page uses.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StaffSnapshot:
    """Everything that decides a caller's capabilities in one tournament.

    Loaded once (:func:`staff_snapshot`), then answered in Python for any league.
    """

    everything: bool = False  # site admin, region admin or host
    grants: frozenset[str] = frozenset()  # permission keys of their roles
    reviewed: frozenset[int] = frozenset()  # league ids with a Reviewer row
    reviewed_sports: frozenset[str] = frozenset()  # the sports of those leagues

    def caps(self, league: League | None = None, sport: str | None = None) -> frozenset[Cap]:
        """Capabilities in ``league`` (or anywhere in ``sport``, or anywhere at all)."""
        if self.everything:
            return frozenset(Cap)
        if league is not None:
            sport = league.league_type
        caps: set[Cap] = set()
        for role_key in self.grants:
            role = ROLES.get(role_key)
            if role is not None and (sport is None or role.sport == sport):
                caps |= role.caps
        if league is not None:
            reviews = league.pk in self.reviewed
        else:
            reviews = bool(self.reviewed) and (sport is None or sport in self.reviewed_sports)
        if reviews:
            caps |= REVIEWER_CAPS
        return frozenset(caps)

    @property
    def has_role(self) -> bool:
        """Any staff seat here: admin, host, a role grant or a reviewer row (not referees)."""
        return self.everything or bool(self.grants) or bool(self.reviewed)

    def role_labels(self) -> list[str]:
        keys = set(self.grants)
        keys |= {REVIEWER_ROLES[s] for s in self.reviewed_sports if s in REVIEWER_ROLES}
        return [role.label for key, role in ROLES.items() if key in keys]


_NOBODY = StaffSnapshot()
_EVERYTHING = StaffSnapshot(everything=True)


def staff_snapshot(
    user_or_token,
    tournament: Tournament | None = None,
    *,
    slug: str | None = None,
    is_admin: bool | None = None,
    membership_role: str | None = None,
    with_reviews: bool = True,
) -> StaffSnapshot:
    """Load the caller's snapshot for ``tournament`` (or the tournament with ``slug``).

    Callers that already know ``is_admin`` and ``membership_role`` (the sidebar) pass
    them to save the queries; then ``membership_role=None`` means "no membership".
    ``with_reviews=False`` skips the reviewer lookup (no rescue league to review in).
    """
    user = _resolve_principal(user_or_token)
    if user is None:
        return _NOBODY
    where = {"tournament": tournament} if tournament is not None else {"tournament__slug": slug}
    if is_admin is None:
        if tournament is None:
            raise ValueError("staff_snapshot(slug=...) needs is_admin and membership_role")
        is_admin = _is_admin_of(user, tournament.region)
        membership_role = (
            TournamentMembership.objects.filter(user=user, **where)
            .values_list("role", flat=True)
            .first()
        )
    if is_admin or membership_role == TournamentMembership.Role.HOST:
        return _EVERYTHING
    person = {f"person__{key}": value for key, value in where.items()}
    return StaffSnapshot(
        grants=frozenset(
            held_permissions(person__user=user, **person).values_list("role__permission", flat=True)
        ),
        **(_reviewed_leagues(user, **where) if with_reviews else {}),
    )


def _reviewed_leagues(user: User, **where) -> dict:
    from documents.models import Reviewer

    where = {f"league__{key}": value for key, value in where.items()}
    rows = list(
        Reviewer.objects.filter(user=user, **where).values_list("league_id", "league__league_type")
    )
    return {
        "reviewed": frozenset(pk for pk, _ in rows),
        "reviewed_sports": frozenset(sport for _, sport in rows),
    }


def can(
    user_or_token,
    tournament: Tournament,
    cap: Cap,
    *,
    league: League | None = None,
    sport: str | None = None,
) -> bool:
    """Whether the caller holds ``cap`` in ``league`` (or anywhere in ``sport``, or
    anywhere in the tournament when neither is given)."""
    snapshot = staff_snapshot(user_or_token, tournament, with_reviews=cap in REVIEWER_CAPS)
    return cap in snapshot.caps(league, sport)


def leagues_for(
    user_or_token, tournament: Tournament, cap: Cap, sport: str | None = None
) -> QuerySet[League]:
    """The tournament's leagues (of ``sport`` if given) in which the caller holds ``cap``.

    Hosts and site admins hold every capability, so they get every league. A reviewer cap
    (``REVIEWER_CAPS``) also looks up the caller's reviewer rows, as ``can`` does."""
    leagues = League.objects.filter(tournament=tournament)
    if sport:
        leagues = leagues.filter(league_type=sport)
    snapshot = staff_snapshot(user_or_token, tournament, with_reviews=cap in REVIEWER_CAPS)
    if snapshot.everything:
        return leagues
    return leagues.filter(pk__in=[lg.pk for lg in leagues if cap in snapshot.caps(lg)])


# ---------------------------------------------------------------------------
# Who may grant which role (Users & roles panel).
# ---------------------------------------------------------------------------


def _chair_sports(user: User, tournament: Tournament) -> set[str]:
    """Sports in which ``user`` sits on the committee."""
    return {
        ROLES[key].sport
        for key in held_permissions(
            person__user=user,
            person__tournament=tournament,
            role__permission__in=[r.key for r in ROLES.values() if r.committee],
        ).values_list("role__permission", flat=True)
    }


def grantable_roles(user_or_token, tournament: Tournament) -> list[Role]:
    """The roles the caller may grant and revoke.

    Hosts and admins: every role. A committee member: the non-committee roles of their
    sport.
    """
    user = _resolve_principal(user_or_token)
    if user is None:
        return []
    if staff_snapshot(user, tournament).everything:
        return list(ROLES.values())
    chair_sports = _chair_sports(user, tournament)
    return [r for r in ROLES.values() if r.sport in chair_sports and not r.committee]


def is_linked_referee(user, slug: str) -> bool:
    """Whether ``user`` is linked to a Referee of the tournament ``slug``.

    Remembered on the user object, so the view and the nav context processor share one query.
    """
    from soccer.models import Referee

    cache = user.__dict__.setdefault("_linked_referee", {})
    if slug not in cache:
        cache[slug] = Referee.objects.filter(tournament__slug=slug, user=user).exists()
    return cache[slug]
