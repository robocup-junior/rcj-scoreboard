"""Tournament / league / stage scoping and access gates for views.

Checks run visibility -> login -> role, so a private tournament 404s exactly like a
missing one. Keep these mixins leftmost: a ``LoginRequiredMixin`` to their left would
redirect first and leak slug existence.
"""

from functools import cached_property

from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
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
        if not tournaments_visible_to(request.user).filter(pk=self.tournament.pk).exists():
            raise Http404

    def url_kwargs(self) -> dict:
        return {"slug": self.tournament.slug}

    def url(self, name: str, **kwargs) -> str:
        """``reverse(name)`` with the scope kwargs pre-filled."""
        return reverse(name, kwargs={**self.url_kwargs(), **kwargs})

    def scope_context(self) -> dict:
        """Scoped rows plus permission flags that only query if a template reads them."""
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
    """Anyone who can see the tournament."""

    def dispatch(self, request, *args, **kwargs):
        self.ensure_visible(request)
        return super().dispatch(request, *args, **kwargs)


_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def archived_response(request, tournament):
    """423 Locked for a write to an archived tournament: JSON for fetch callers, else a page."""
    wants_json = request.content_type == "application/json" or "application/json" in (
        request.headers.get("Accept", "")
    )
    if wants_json:
        return JsonResponse({"ok": False, "reason": "archived"}, status=423)
    ctx = {"tournament": tournament, "can_edit": can_edit_tournament(request.user, tournament)}
    return render(request, "tournament/archived.html", ctx, status=423)


class RoleRequiredMixin(TournamentScopedMixin):
    """Subclasses supply ``has_required_role``.

    Also the archive write lock: every tournament-scoped POST passes through here, so
    an archived tournament refuses writes after the role check (outsiders still get
    404/403). Only a POST that writes nothing may set ``allow_when_archived``.
    """

    allow_when_archived = False

    def has_required_role(self, user, tournament) -> bool:
        raise NotImplementedError

    def dispatch(self, request, *args, **kwargs):
        self.ensure_visible(request)
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not self.has_required_role(request.user, self.tournament):
            raise PermissionDenied
        if (
            self._handles(request.method)
            and request.method not in _SAFE_METHODS
            and self.tournament.is_archived
            and not self.allow_when_archived
        ):
            return archived_response(request, self.tournament)
        return super().dispatch(request, *args, **kwargs)

    def _handles(self, method) -> bool:
        """Whether View.dispatch would route ``method`` to a handler (else it is a 405)."""
        method = method.lower()
        return method in self.http_method_names and hasattr(self, method)


class LoginRequiredVisibleMixin(RoleRequiredMixin):
    def has_required_role(self, user, tournament) -> bool:
        return True


class EditorRequiredMixin(RoleRequiredMixin):
    def has_required_role(self, user, tournament) -> bool:
        return can_enter_results(user, tournament)


class HostRequiredMixin(RoleRequiredMixin):
    def has_required_role(self, user, tournament) -> bool:
        return can_edit_tournament(user, tournament)


class RegionAdminRequiredMixin(LoginRequiredMixin):
    """Superusers and admins of at least one region (tournament creation)."""

    def dispatch(self, request, *args, **kwargs):
        user = request.user
        if (
            user.is_authenticated
            and not user.is_superuser
            and not RegionAdmin.objects.filter(user=user).exists()
        ):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)
