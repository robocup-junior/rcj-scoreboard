"""Tournament / league / stage scoping and access gates for views.

Checks run visibility -> login -> role, so a private tournament 404s exactly like a
missing one. Keep these mixins leftmost: a ``LoginRequiredMixin`` to their left would
redirect first and leak slug existence.
"""

from functools import cached_property

from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.functional import SimpleLazyObject

from core.models import League, RegionAdmin, Stage, Tournament
from core.roles import ROLES, Cap, editor_caps
from core.scopes import (
    StaffSnapshot,
    can_edit_tournament,
    can_enter_results,
    staff_snapshot,
    tournaments_visible_to,
)


def role_denied_message(role: str, tournament: Tournament) -> str:
    """The 403 page's reason for a missing tournament role, e.g. ``role="hosts"``.

    Every tournament role check also lets in the region's admins and site admins.
    """
    return f"This page is only for {role} of {tournament.name}, its region admins and site admins."


class NotGrantableDenied(PermissionDenied):
    """A 403 no role grant can lift (e.g. read-only system rows); the page skips that advice."""


class RegionAdminDenied(PermissionDenied):
    """A 403 only region admin rights lift; the page says a site admin grants them."""


class SiteAdminDenied(PermissionDenied):
    """A 403 on a site-admin-only page; the page says only a site admin can help."""


class TournamentScopedMixin:
    """Resolve ``self.tournament`` from the ``slug`` URL kwarg."""

    tournament_url_kwarg = "slug"

    @cached_property
    def tournament(self) -> Tournament:
        return get_object_or_404(Tournament, slug=self.kwargs.get(self.tournament_url_kwarg))

    def ensure_visible(self, request) -> None:
        if not tournaments_visible_to(request.user).filter(pk=self.tournament.pk).exists():
            raise Http404

    @cached_property
    def staff(self) -> StaffSnapshot:
        """The caller's roles here, loaded once per request (see ``core.scopes``)."""
        return staff_snapshot(self.request.user, self.tournament)

    def url_kwargs(self) -> dict:
        return {"slug": self.tournament.slug}

    def url(self, name: str, **kwargs) -> str:
        """``reverse(name)`` with the scope kwargs pre-filled."""
        return reverse(name, kwargs={**self.url_kwargs(), **kwargs})

    def scope_context(self) -> dict:
        """Scoped rows plus permission flags that only query if a template reads them.

        ``caps`` holds the caller's ``core.roles.Cap`` values in this page's league (else in
        the view's ``capability_sport``, else anywhere in the tournament):
        ``{% if "rescue.maps.edit" in caps %}``.
        """
        user = self.request.user
        league = self.league if isinstance(self, LeagueScopedMixin) else None
        sport = getattr(self, "capability_sport", None)
        return {
            "tournament": self.tournament,
            "can_edit": SimpleLazyObject(lambda: can_edit_tournament(user, self.tournament)),
            "can_enter_results": SimpleLazyObject(lambda: can_enter_results(user, self.tournament)),
            "caps": SimpleLazyObject(lambda: self._template_caps(league, sport)),
        }

    def get_context_data(self, **kwargs):
        parent = getattr(super(), "get_context_data", None)
        ctx = parent(**kwargs) if parent else dict(kwargs)
        for key, value in self.scope_context().items():
            ctx.setdefault(key, value)
        return ctx

    def _template_caps(self, league, sport) -> frozenset:
        caps = self.staff.caps(league, sport)
        wide_only = getattr(self, "tournament_wide_caps", frozenset()) & caps
        if wide_only and league is None:
            caps -= wide_only - self.staff.caps(None, sport, sport_wide=True)
        return caps


class LeagueScopedMixin(TournamentScopedMixin):
    """Adds ``self.league`` from the ``abbrev`` URL kwarg (case-insensitive)."""

    league_url_kwarg = "abbrev"

    @cached_property
    def league(self) -> League:
        abbrev = self.kwargs.get(self.league_url_kwarg, "")
        return get_object_or_404(League, tournament=self.tournament, abbrev=abbrev.upper())

    def url_kwargs(self) -> dict:
        return {**super().url_kwargs(), "abbrev": self.league.abbrev}

    def scope_context(self) -> dict:
        return {**super().scope_context(), "league": self.league}


class StageScopedMixin(LeagueScopedMixin):
    """Adds ``self.stage`` from the ``pk`` URL kwarg, scoped to the league (tampering 404s)."""

    stage_url_kwarg = "pk"

    @cached_property
    def stage(self) -> Stage:
        return get_object_or_404(
            Stage, pk=self.kwargs.get(self.stage_url_kwarg), league=self.league
        )

    def url_kwargs(self) -> dict:
        return {**super().url_kwargs(), "pk": self.stage.pk}

    def scope_context(self) -> dict:
        return {**super().scope_context(), "stage": self.stage}


class PublicOrMemberMixin(TournamentScopedMixin):
    """Anyone who can see the tournament."""

    def dispatch(self, request, *args, **kwargs):
        self.ensure_visible(request)
        return super().dispatch(request, *args, **kwargs)


class RoleRequiredMixin(TournamentScopedMixin):
    """Subclasses supply ``has_required_role``; ``required_role`` names it on the 403 page."""

    required_role = ""

    def has_required_role(self, user, tournament) -> bool:
        raise NotImplementedError

    def permission_denied_message(self) -> str:
        if not self.required_role:
            return ""
        return role_denied_message(self.required_role, self.tournament)

    def dispatch(self, request, *args, **kwargs):
        self.ensure_visible(request)
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not self.has_required_role(request.user, self.tournament):
            raise PermissionDenied(self.permission_denied_message())
        return super().dispatch(request, *args, **kwargs)


class LoginRequiredVisibleMixin(RoleRequiredMixin):
    def has_required_role(self, user, tournament) -> bool:
        return True


class EditorRequiredMixin(RoleRequiredMixin):
    required_role = "editors and hosts"

    def has_required_role(self, user, tournament) -> bool:
        return can_enter_results(user, tournament)


class HostRequiredMixin(RoleRequiredMixin):
    required_role = "hosts"

    def has_required_role(self, user, tournament) -> bool:
        return can_edit_tournament(user, tournament)


class CapabilityRequiredMixin(RoleRequiredMixin):
    """Gate on a hardcoded capability (``core.roles.Cap``) instead of a role.

    ``required_caps`` is one ``Cap`` for every method, or ``{"GET": cap, "POST": cap}``;
    a method missing from the dict uses ``"GET"`` when safe and ``"POST"`` otherwise.
    The check runs in ``self.league`` when the view resolves one (League/Stage scoped),
    else in ``capability_sport`` (``None``: any sport of the tournament).
    """

    required_caps: Cap | dict[str, Cap] | None = None
    capability_sport: str | None = None
    # Caps that change tournament-wide objects: only sport-wide grants hold them here.
    tournament_wide_caps: frozenset[Cap] = frozenset()

    def required_cap(self, method: str) -> Cap:
        caps = self.required_caps
        if caps is None:
            raise ImproperlyConfigured(f"{type(self).__name__} sets no required_caps")
        if not isinstance(caps, dict):
            return caps
        if method in caps:
            return caps[method]
        return caps["GET" if method in ("GET", "HEAD", "OPTIONS") else "POST"]

    def capability_league(self) -> League | None:
        return self.league if isinstance(self, LeagueScopedMixin) else None

    def holds(self, cap: Cap) -> bool:
        league = self.capability_league()
        if cap in self.tournament_wide_caps and league is None:
            return cap in self.staff.caps(None, self.capability_sport, sport_wide=True)
        return cap in self.staff.caps(league, self.capability_sport)

    def has_required_role(self, user, tournament) -> bool:
        return self.holds(self.required_cap(self.request.method))

    def permission_denied_message(self) -> str:
        cap = self.required_cap(self.request.method)
        league = self.capability_league()
        sport = league.league_type if league is not None else self.capability_sport
        names = [r.label for r in ROLES.values() if cap in r.caps and sport in (None, r.sport)]
        if cap in editor_caps(sport):
            names.append("editors")
        holders = f"{', '.join(names)} and hosts" if names else "hosts"
        return role_denied_message(holders, self.tournament)


class RegionAdminRequiredMixin(LoginRequiredMixin):
    """Superusers and admins of at least one region (tournament creation)."""

    def dispatch(self, request, *args, **kwargs):
        user = request.user
        if (
            user.is_authenticated
            and not user.is_superuser
            and not RegionAdmin.objects.filter(user=user).exists()
        ):
            raise RegionAdminDenied("Only region admins and site admins can create tournaments.")
        return super().dispatch(request, *args, **kwargs)
