"""Tournament-scoped permission predicates and visibility querysets.

Every function takes ``user_or_token`` and normalises it via ``_resolve_principal``:
``None`` for anonymous / inactive callers, the ``User`` otherwise. Queryset-returning
functions stay composable (no ordering or slicing).
"""

from collections.abc import Iterable

from django.contrib.auth.models import AnonymousUser
from django.db.models import Q, QuerySet

from core.models import Region, RegionAdmin, Tournament, TournamentMembership, User

_EDIT_ROLES = [TournamentMembership.Role.HOST, TournamentMembership.Role.EDITOR]


def _resolve_principal(user_or_token) -> User | None:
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
    """Tournaments where the caller is host or editor (or region / site admin)."""
    user = _resolve_principal(user_or_token)
    if user is None:
        return Tournament.objects.none()
    if user.is_superuser:
        return Tournament.objects.all()
    # Roles are filtered explicitly so a future non-editing role never gains edit rights here.
    member_of = TournamentMembership.objects.filter(user=user, role__in=_EDIT_ROLES).values(
        "tournament"
    )
    return Tournament.objects.filter(Q(region__in=_admin_regions(user)) | Q(pk__in=member_of))


def _has_role(user_or_token, tournament: Tournament, roles: Iterable[str]) -> bool:
    user = _resolve_principal(user_or_token)
    if user is None:
        return False
    if user.is_superuser:
        return True
    # region_id avoids the lazy FK fetch; this runs on every request.
    if RegionAdmin.objects.filter(user=user, region_id=tournament.region_id).exists():
        return True
    return TournamentMembership.objects.filter(
        user=user, tournament=tournament, role__in=roles
    ).exists()


def can_edit_tournament(user_or_token, tournament: Tournament) -> bool:
    """Site admin, region admin or host."""
    return _has_role(user_or_token, tournament, [TournamentMembership.Role.HOST])


def can_enter_results(user_or_token, tournament: Tournament) -> bool:
    """Site admin, region admin, host or editor."""
    return _has_role(user_or_token, tournament, _EDIT_ROLES)


def can_manage_members(user_or_token, tournament: Tournament) -> bool:
    return can_edit_tournament(user_or_token, tournament)


def can_create_tournament_in_region(user_or_token, region: Region) -> bool:
    """Site admins anywhere; region admins in their own regions."""
    user = _resolve_principal(user_or_token)
    if user is None:
        return False
    if user.is_superuser:
        return True
    return RegionAdmin.objects.filter(user=user, region=region).exists()
