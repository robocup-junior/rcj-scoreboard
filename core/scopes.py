"""Tournament permission predicates and composable (unordered) visibility querysets."""

from dataclasses import dataclass

from django.contrib.auth.models import AnonymousUser
from django.db.models import Q, QuerySet

from core.models import (
    League,
    Region,
    RegionAdmin,
    StaffGrant,
    Tournament,
    TournamentMembership,
    User,
)
from core.roles import (
    REVIEWER_ROLE,
    ROLES,
    WORK_CAPS,
    Cap,
    Role,
    Sport,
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
    user = _resolve_principal(user_or_token)
    if user is None:
        return Tournament.objects.filter(is_public=True)
    if user.is_superuser:
        return Tournament.objects.all()
    member_of = TournamentMembership.objects.filter(user=user).values("tournament")
    granted = StaffGrant.objects.filter(user=user).values("tournament")
    return Tournament.objects.filter(
        Q(is_public=True)
        | Q(region__in=_admin_regions(user))
        | Q(pk__in=member_of)
        | Q(pk__in=granted)
        | Q(pk__in=_reviewer_tournaments(user))
        | Q(pk__in=_referee_tournaments(user))
    )


def _reviewer_tournaments(user):
    from rescue.models import RescueDocumentReviewer

    return RescueDocumentReviewer.objects.filter(user=user).values("league__tournament")


def _referee_tournaments(user):
    # Visibility only: a linked referee reaches "My matches"; internal data stays capability-gated.
    from soccer.models import Referee

    return Referee.objects.filter(user=user).values("tournament")


def tournaments_editable_by(user_or_token) -> QuerySet[Tournament]:
    user = _resolve_principal(user_or_token)
    if user is None:
        return Tournament.objects.none()
    if user.is_superuser:
        return Tournament.objects.all()
    # Membership is host-only, so any membership grants edit rights.
    member_of = TournamentMembership.objects.filter(user=user).values("tournament")
    return Tournament.objects.filter(Q(region__in=_admin_regions(user)) | Q(pk__in=member_of))


def _is_admin_of(user: User, region_id) -> bool:
    return user.is_superuser or RegionAdmin.objects.filter(user=user, region_id=region_id).exists()


def can_edit_tournament(user_or_token, tournament: Tournament) -> bool:
    """Site admin, region admin or host."""
    user = _resolve_principal(user_or_token)
    if user is None:
        return False
    # region_id avoids the lazy FK fetch; this runs on every request.
    return (
        _is_admin_of(user, tournament.region_id)
        or TournamentMembership.objects.filter(user=user, tournament=tournament).exists()
    )


def can_manage_members(user_or_token, tournament: Tournament) -> bool:
    return can_edit_tournament(user_or_token, tournament)


def can_create_tournament_in_region(user_or_token, region: Region) -> bool:
    user = _resolve_principal(user_or_token)
    return user is not None and _is_admin_of(user, region.pk)


# ---------------------------------------------------------------------------
# Capabilities (core.roles): the guard every staff page uses.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StaffSnapshot:
    """Everything that decides a caller's capabilities in one tournament.

    Loaded once (:func:`staff_snapshot`), then answered in Python for any league.
    """

    everything: bool = False  # site admin, region admin or host
    grants: frozenset[str] = frozenset()  # role keys
    reviewed: frozenset[int] = frozenset()  # league ids with a RescueDocumentReviewer row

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
            reviews = bool(self.reviewed) and sport in (None, Sport.RESCUE)
        if reviews:
            caps |= ROLES[REVIEWER_ROLE].caps
        return frozenset(caps)

    @property
    def scoped(self) -> bool:
        """A staff role holder without host rights: sees only their own pages."""
        return not self.everything and bool(self.grants or self.reviewed)

    def works_in(self, league: League) -> bool:
        """Whether ``league`` is part of the caller's work (``core.roles.WORK_CAPS``)."""
        return bool(self.caps(league) & WORK_CAPS)

    def role_labels(self) -> list[str]:
        keys = set(self.grants)
        if self.reviewed:
            keys.add(REVIEWER_ROLE)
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
        is_admin = _is_admin_of(user, tournament.region_id)
        membership_role = (
            TournamentMembership.objects.filter(user=user, **where)
            .values_list("role", flat=True)
            .first()
        )
    if is_admin or membership_role == TournamentMembership.Role.HOST:
        return _EVERYTHING
    return StaffSnapshot(
        grants=frozenset(
            StaffGrant.objects.filter(user=user, **where).values_list("role", flat=True)
        ),
        reviewed=_reviewed_leagues(user, **where) if with_reviews else frozenset(),
    )


def _reviewed_leagues(user: User, **where) -> frozenset[int]:
    from rescue.models import RescueDocumentReviewer

    where = {f"league__{key}": value for key, value in where.items()}
    return frozenset(
        RescueDocumentReviewer.objects.filter(user=user, **where).values_list(
            "league_id", flat=True
        )
    )


def can(
    user_or_token,
    tournament: Tournament,
    cap: Cap,
    *,
    league: League | None = None,
    sport: str | None = None,
) -> bool:
    """Whether the caller holds ``cap`` in ``league`` (or anywhere in ``sport``, or
    anywhere in the tournament when neither is given).

    Site/region admins and hosts hold everything; everyone else needs a matching
    staff grant.
    """
    user = _resolve_principal(user_or_token)
    if user is None:
        return False
    if _is_admin_of(user, tournament.region_id):
        return True
    role = (
        TournamentMembership.objects.filter(user=user, tournament=tournament)
        .values_list("role", flat=True)
        .first()
    )
    if role == TournamentMembership.Role.HOST:
        return True
    # Only now pay for the grant lookups (the common host path stops above).
    snapshot = staff_snapshot(
        user,
        tournament,
        is_admin=False,
        membership_role=role,
        with_reviews=cap in ROLES[REVIEWER_ROLE].caps,
    )
    return cap in snapshot.caps(league, sport)


def leagues_with(user_or_token, tournament: Tournament, cap: Cap) -> QuerySet[League]:
    """The tournament's leagues in which the caller holds ``cap``."""
    leagues = League.objects.filter(tournament=tournament)
    snapshot = staff_snapshot(user_or_token, tournament)
    if snapshot.everything:
        return leagues
    ids = [lg.pk for lg in leagues if cap in snapshot.caps(lg)]
    return leagues.filter(pk__in=ids)


# ---------------------------------------------------------------------------
# Who may grant which role (Users & roles panel).
# ---------------------------------------------------------------------------


def _chair_sports(user: User, tournament: Tournament) -> set[str]:
    """Sports in which ``user`` sits on the committee."""
    return {
        ROLES[key].sport
        for key in StaffGrant.objects.filter(
            user=user,
            tournament=tournament,
            role__in=[r.key for r in ROLES.values() if r.committee],
        ).values_list("role", flat=True)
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


def can_revoke_role(user_or_token, tournament: Tournament, role_key: str) -> bool:
    """Whether the caller may remove a grant of ``role_key``."""
    return any(r.key == role_key for r in grantable_roles(user_or_token, tournament))
