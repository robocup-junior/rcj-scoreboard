"""View mixins that scope a request to a tournament / league / stage and gate access.

Access checks run visibility -> authentication -> role. A private tournament
must be indistinguishable from a nonexistent one, so the visibility check
comes first and answers 404 (never 403 or a login redirect). Keep these
mixins leftmost in a view's bases; a ``LoginRequiredMixin`` to their left
would redirect before the visibility check and leak slug existence.

Scoped mixins expose the resolved rows as cached properties
(``self.tournament`` / ``self.league`` / ``self.stage``), build URLs with
``self.url(name, **extra)`` (the scope kwargs are filled in) and inject the
rows plus lazy ``can_edit`` / ``can_enter_results`` flags into the template
context.
"""

from functools import cached_property

from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.functional import SimpleLazyObject

from core.models import League, RegionAdmin, Stage, Tournament
from core.scopes import can_edit_tournament, can_enter_results, tournaments_visible_to


class TournamentScopedMixin:
    """Resolve ``self.tournament`` from the ``slug`` URL kwarg."""

    tournament_url_kwarg = "slug"

    @cached_property
    def tournament(self) -> Tournament:
        return get_object_or_404(Tournament, slug=self.kwargs.get(self.tournament_url_kwarg))

    def ensure_visible(self, request) -> None:
        """404 unless the caller may see the tournament (private slugs never leak)."""
        if not tournaments_visible_to(request.user).filter(pk=self.tournament.pk).exists():
            raise Http404

    def url_kwargs(self) -> dict:
        return {"slug": self.tournament.slug}

    def url(self, name: str, **kwargs) -> str:
        """``reverse(name)`` with the scope kwargs (slug / abbrev / pk) pre-filled."""
        return reverse(name, kwargs={**self.url_kwargs(), **kwargs})

    def scope_context(self) -> dict:
        """Scoped rows plus lazy permission flags; only evaluated if a template reads them."""
        user = self.request.user
        return {
            "tournament": self.tournament,
            "can_edit": SimpleLazyObject(lambda: can_edit_tournament(user, self.tournament)),
            "can_enter_results": SimpleLazyObject(lambda: can_enter_results(user, self.tournament)),
        }

    def get_context_data(self, **kwargs):
        parent = getattr(super(), "get_context_data", None)
        ctx = parent(**kwargs) if parent else dict(kwargs)
        for key, value in self.scope_context().items():
            ctx.setdefault(key, value)
        return ctx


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
    """Allow anyone who can see the tournament; deny with 404."""

    def dispatch(self, request, *args, **kwargs):
        self.ensure_visible(request)
        return super().dispatch(request, *args, **kwargs)


class RoleRequiredMixin(TournamentScopedMixin):
    """Visibility -> login -> ``has_required_role``; subclasses supply the role test."""

    def has_required_role(self, user, tournament) -> bool:
        raise NotImplementedError

    def dispatch(self, request, *args, **kwargs):
        self.ensure_visible(request)
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not self.has_required_role(request.user, self.tournament):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


class LoginRequiredVisibleMixin(RoleRequiredMixin):
    """Any authenticated caller who can see the tournament."""

    def has_required_role(self, user, tournament) -> bool:
        return True


class EditorRequiredMixin(RoleRequiredMixin):
    """Callers who may enter results (site / region admin, host, editor)."""

    def has_required_role(self, user, tournament) -> bool:
        return can_enter_results(user, tournament)


class HostRequiredMixin(RoleRequiredMixin):
    """Callers who may edit tournament configuration (site / region admin, host)."""

    def has_required_role(self, user, tournament) -> bool:
        return can_edit_tournament(user, tournament)


class RegionAdminRequiredMixin(LoginRequiredMixin):
    """Login plus admin of at least one region (or superuser). For tournament creation."""

    def dispatch(self, request, *args, **kwargs):
        user = request.user
        if (
            user.is_authenticated
            and not user.is_superuser
            and not RegionAdmin.objects.filter(user=user).exists()
        ):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)
