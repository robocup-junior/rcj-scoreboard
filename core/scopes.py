"""Single source of truth for tournament-scoped permissions.

Each function accepts ``user_or_token`` and calls
:func:`_resolve_principal` to normalise it to either:

- ``None``     — anonymous path (``None`` / ``AnonymousUser`` / inactive User)
- a ``User``   — authenticated path
- (future)     — an ``ApiToken`` for #32; unknown types raise today

Consolidating resolution into a single helper avoids an implicit
call-order invariant — the combined helper cannot be half-called.

Queryset-returning functions stay composable (no ordering, no slicing,
no pagination) — callers refine as needed.
"""

from collections.abc import Iterable

from django.contrib.auth.models import AnonymousUser
from django.db.models import Q, QuerySet

from core.models import Region, RegionAdmin, Tournament, TournamentMembership, User


def _resolve_principal(user_or_token) -> User | None:
    """Normalise ``user_or_token`` to an authenticated principal or None.

    Returns None for anonymous callers (``None`` / ``AnonymousUser`` /
    inactive ``User``). Returns the ``User`` instance for an authenticated,
    active caller. Raises ``NotImplementedError`` for any other type —
    ``ApiToken`` support lands in #32, where the return type becomes
    ``User | ApiToken | None`` and callers ``isinstance``-dispatch on the
    token branch. Making the stub loud is intentional so a token cannot
    silently be treated as "no access".
    """
    if user_or_token is None or isinstance(user_or_token, AnonymousUser):
        return None
    if isinstance(user_or_token, User):
        return user_or_token if user_or_token.is_active else None
    raise NotImplementedError("ApiToken support lands in #32")


def tournaments_visible_to(user_or_token) -> QuerySet[Tournament]:
    """Tournaments the caller may *see* (list views, detail reads)."""
    user = _resolve_principal(user_or_token)
    if user is None:
        return Tournament.objects.filter(is_public=True)
    if user.is_superuser:
        return Tournament.objects.all()
    admin_regions = RegionAdmin.objects.filter(user=user).values("region")
    member_tournaments = TournamentMembership.objects.filter(user=user).values("tournament")
    return Tournament.objects.filter(
        Q(is_public=True) | Q(region__in=admin_regions) | Q(pk__in=member_tournaments)
    )


def tournaments_editable_by(user_or_token) -> QuerySet[Tournament]:
    """Tournaments where the caller has *any* edit right (host OR editor)."""
    user = _resolve_principal(user_or_token)
    if user is None:
        return Tournament.objects.none()
    if user.is_superuser:
        return Tournament.objects.all()
    admin_regions = RegionAdmin.objects.filter(user=user).values("region")
    # Filter role explicitly: today's enum has only HOST/EDITOR (both edit-
    # capable), but a future role addition (e.g. `viewer`, `referee`) must
    # NOT silently get edit rights here. The filter pins the policy at the
    # scope layer, not at the enum definition.
    member_tournaments = TournamentMembership.objects.filter(
        user=user,
        role__in=[TournamentMembership.Role.HOST, TournamentMembership.Role.EDITOR],
    ).values("tournament")
    return Tournament.objects.filter(Q(region__in=admin_regions) | Q(pk__in=member_tournaments))


# ---------------------------------------------------------------------------
# Per-tournament predicates
# ---------------------------------------------------------------------------


def _is_region_admin(user: User, tournament: Tournament) -> bool:
    # Compare on region_id (already loaded with the Tournament row) instead
    # of tournament.region (which triggers a lazy FK fetch). Permission
    # checks fire on every request, so saving one SELECT per call matters.
    return RegionAdmin.objects.filter(user=user, region_id=tournament.region_id).exists()


def _has_membership_role(user: User, tournament: Tournament, roles: Iterable[str]) -> bool:
    return TournamentMembership.objects.filter(
        user=user,
        tournament=tournament,
        role__in=roles,
    ).exists()


def can_edit_tournament(user_or_token, tournament: Tournament) -> bool:
    """True if the caller may edit tournament config (site / region / host)."""
    user = _resolve_principal(user_or_token)
    if user is None:
        return False
    if user.is_superuser:
        return True
    if _is_region_admin(user, tournament):
        return True
    return _has_membership_role(user, tournament, [TournamentMembership.Role.HOST])


def can_enter_results(user_or_token, tournament: Tournament) -> bool:
    """True if the caller may write match results (site / region / host / editor)."""
    user = _resolve_principal(user_or_token)
    if user is None:
        return False
    if user.is_superuser:
        return True
    if _is_region_admin(user, tournament):
        return True
    return _has_membership_role(
        user,
        tournament,
        [TournamentMembership.Role.HOST, TournamentMembership.Role.EDITOR],
    )


def can_manage_members(user_or_token, tournament: Tournament) -> bool:
    """True if the caller may invite / remove tournament members.

    Kept separate from ``can_edit_tournament`` per spec §10.3 which lists
    the two rights as independent rows; the v1 permission sets happen to
    coincide but a future role (e.g. a billing-only admin) could diverge
    them without touching call sites.
    """
    return can_edit_tournament(user_or_token, tournament)


def can_create_tournament_in_region(user_or_token, region: Region) -> bool:
    """True if the caller may create a tournament in ``region``.

    Site admins may create anywhere. Region admins may create only in
    regions they administer. Editors / hosts / anonymous get no rights
    from this predicate — creation is a region-admin concern, orthogonal
    to any tournament-scoped role.
    """
    user = _resolve_principal(user_or_token)
    if user is None:
        return False
    if user.is_superuser:
        return True
    return RegionAdmin.objects.filter(user=user, region=region).exists()


def can_create_tournaments(user_or_token) -> bool:
    """True if the caller may create a tournament in *some* region.

    Site admins may create anywhere. Region admins qualify by
    administering at least one region. The region-agnostic variant of
    :func:`can_create_tournament_in_region` — for gates that fire
    before any region is chosen (create buttons, the create-view
    guard); the form's region field still narrows per region.
    """
    user = _resolve_principal(user_or_token)
    if user is None:
        return False
    if user.is_superuser:
        return True
    return RegionAdmin.objects.filter(user=user).exists()
