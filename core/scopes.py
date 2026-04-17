"""Single source of truth for tournament-scoped permissions.

Each function accepts ``user_or_token`` and dispatches on caller type
via :func:`_classify_caller`:

- ``None`` / ``AnonymousUser`` / inactive ``User`` → anonymous branch.
- Authenticated, active ``User``                   → user branch.
- Any other type                                   → ``NotImplementedError``.
  ``ApiToken`` support lands in #32; making the stub loud is intentional
  so a token slipping in silently can never be interpreted as "no access".

Consolidating classification into a single helper avoids an implicit
call-order invariant between separate ``_is_anon`` / ``_require_known_caller``
checks — the combined helper cannot be half-called.

Queryset-returning functions stay composable (no ordering, no slicing,
no pagination) — callers refine as needed.
"""

from django.contrib.auth.models import AnonymousUser
from django.db.models import Q, QuerySet

from core.models import RegionAdmin, Tournament, TournamentMembership, User


def _classify_caller(user_or_token) -> str:
    """Classify ``user_or_token`` for scope dispatch.

    Returns ``"anon"`` for None, AnonymousUser, and inactive User.
    Returns ``"user"`` for an authenticated active User.
    Raises ``NotImplementedError`` for anything else — ``ApiToken``
    support lands in #32; the loud stub is intentional so a token
    slipping in cannot silently be interpreted as "no access".
    """
    if user_or_token is None or isinstance(user_or_token, AnonymousUser):
        return "anon"
    if isinstance(user_or_token, User):
        return "anon" if not user_or_token.is_active else "user"
    raise NotImplementedError("ApiToken support lands in #32")


def tournaments_visible_to(user_or_token) -> QuerySet[Tournament]:
    """Tournaments the caller may *see* (list views, detail reads)."""
    if _classify_caller(user_or_token) == "anon":
        return Tournament.objects.filter(is_public=True)
    user = user_or_token
    if user.is_superuser:
        return Tournament.objects.all()
    admin_regions = RegionAdmin.objects.filter(user=user).values("region")
    member_tournaments = TournamentMembership.objects.filter(user=user).values("tournament")
    return Tournament.objects.filter(
        Q(is_public=True) | Q(region__in=admin_regions) | Q(pk__in=member_tournaments)
    )


def tournaments_editable_by(user_or_token) -> QuerySet[Tournament]:
    """Tournaments where the caller has *any* edit right (host OR editor)."""
    if _classify_caller(user_or_token) == "anon":
        return Tournament.objects.none()
    user = user_or_token
    if user.is_superuser:
        return Tournament.objects.all()
    admin_regions = RegionAdmin.objects.filter(user=user).values("region")
    member_tournaments = TournamentMembership.objects.filter(user=user).values("tournament")
    return Tournament.objects.filter(Q(region__in=admin_regions) | Q(pk__in=member_tournaments))
