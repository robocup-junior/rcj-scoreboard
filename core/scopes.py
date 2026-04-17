"""Single source of truth for tournament-scoped permissions.

Each function accepts ``user_or_token`` and dispatches on caller type:

- ``None`` / ``AnonymousUser`` / inactive ``User`` → anonymous branch.
- Authenticated, active ``User``                   → user branch.
- Any other type                                   → ``NotImplementedError``.
  ``ApiToken`` support lands in #32; making the stub loud is intentional
  so a token slipping in silently can never be interpreted as "no access".

Queryset-returning functions stay composable (no ordering, no slicing,
no pagination) — callers refine as needed.
"""

from django.contrib.auth.models import AnonymousUser
from django.db.models import Q, QuerySet

from core.models import RegionAdmin, Tournament, TournamentMembership, User


def _is_anon(user_or_token) -> bool:
    if user_or_token is None:
        return True
    if isinstance(user_or_token, AnonymousUser):
        return True
    return isinstance(user_or_token, User) and not user_or_token.is_active


def _require_known_caller(user_or_token) -> None:
    if user_or_token is None:
        return
    if isinstance(user_or_token, (AnonymousUser, User)):
        return
    raise NotImplementedError("ApiToken support lands in #32")


def tournaments_visible_to(user_or_token) -> QuerySet[Tournament]:
    """Tournaments the caller may *see* (list views, detail reads)."""
    _require_known_caller(user_or_token)
    if _is_anon(user_or_token):
        return Tournament.objects.filter(is_public=True)
    user = user_or_token
    if user.is_superuser:
        return Tournament.objects.all()
    admin_regions = RegionAdmin.objects.filter(user=user).values("region")
    member_tournaments = TournamentMembership.objects.filter(user=user).values("tournament")
    return Tournament.objects.filter(
        Q(is_public=True) | Q(region__in=admin_regions) | Q(pk__in=member_tournaments)
    ).distinct()
