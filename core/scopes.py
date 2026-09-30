"""Tournament permission predicates and composable (unordered) visibility querysets."""

from collections.abc import Iterable

from django.contrib.auth.models import AnonymousUser
from django.db.models import Q, QuerySet

from core.models import (
    OrganizerRequest,
    Region,
    RegionAdmin,
    Tournament,
    TournamentMembership,
    User,
)

_EDIT_ROLES = [TournamentMembership.Role.HOST, TournamentMembership.Role.EDITOR]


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
    return Tournament.objects.filter(
        Q(is_public=True) | Q(region__in=_admin_regions(user)) | Q(pk__in=member_of)
    )


def tournaments_editable_by(user_or_token) -> QuerySet[Tournament]:
    user = _resolve_principal(user_or_token)
    if user is None:
        return Tournament.objects.none()
    if user.is_superuser:
        return Tournament.objects.all()
    # Roles are filtered explicitly so a future non-editing role never gains edit rights here.
    member_of = TournamentMembership.objects.filter(user=user, role__in=_EDIT_ROLES)
    member_of = member_of.values("tournament")
    return Tournament.objects.filter(Q(region__in=_admin_regions(user)) | Q(pk__in=member_of))


def _is_admin_of(user: User, region_id) -> bool:
    return user.is_superuser or RegionAdmin.objects.filter(user=user, region_id=region_id).exists()


def _has_role(user_or_token, tournament: Tournament, roles: Iterable[str]) -> bool:
    user = _resolve_principal(user_or_token)
    if user is None:
        return False
    # region_id avoids the lazy FK fetch; this runs on every request.
    if _is_admin_of(user, tournament.region_id):
        return True
    memberships = TournamentMembership.objects.filter(user=user, tournament=tournament)
    return memberships.filter(role__in=roles).exists()


def can_edit_tournament(user_or_token, tournament: Tournament) -> bool:
    """Site admin, region admin or host."""
    return _has_role(user_or_token, tournament, [TournamentMembership.Role.HOST])


def can_enter_results(user_or_token, tournament: Tournament) -> bool:
    """Site admin, region admin, host or editor."""
    return _has_role(user_or_token, tournament, _EDIT_ROLES)


def can_manage_members(user_or_token, tournament: Tournament) -> bool:
    return can_edit_tournament(user_or_token, tournament)


def can_create_tournaments(user_or_token) -> bool:
    """Site admin, or admin of at least one region."""
    user = _resolve_principal(user_or_token)
    return user is not None and (
        user.is_superuser or RegionAdmin.objects.filter(user=user).exists()
    )


def regions_administered_by(user_or_token) -> QuerySet[Region]:
    user = _resolve_principal(user_or_token)
    if user is None:
        return Region.objects.none()
    if user.is_superuser:
        return Region.objects.all()
    return Region.objects.filter(pk__in=_admin_regions(user))


def reviewable_requests(user_or_token) -> QuerySet[OrganizerRequest]:
    """Pending organizer requests the caller may approve or decline."""
    return OrganizerRequest.objects.filter(
        status=OrganizerRequest.Status.PENDING,
        region__in=regions_administered_by(user_or_token),
    ).select_related("requester", "region")


def can_create_tournament_in_region(user_or_token, region: Region) -> bool:
    user = _resolve_principal(user_or_token)
    return user is not None and _is_admin_of(user, region.pk)
