"""Django class-based-view mixins that consume core.scopes.

Check order is **visibility → authentication → authorisation**.
Doing auth before visibility would leak private-slug existence to
an unauthenticated visitor (they would see a login redirect only for
slugs that exist; a 404 for others).

**MRO warning:** these mixins must be the *leftmost* auth-related
entry in a view's base-class list. Stacking ``django.contrib.auth.mixins.
LoginRequiredMixin`` (or any dispatch-overriding auth mixin) to the left
of them runs the login redirect BEFORE the visibility check, re-introducing
the slug-existence leak. Prefer the redirect_to_login call already baked
into _RoleGuardedMixin.dispatch over composing with LoginRequiredMixin.
"""

from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404

from core.models import League, RegionAdmin, Stage, Tournament
from core.scopes import can_edit_tournament, can_enter_results, tournaments_visible_to


class _TournamentScopedMixin:
    """Shared plumbing: resolve ``self.tournament`` from the URL slug."""

    #: Override in subclasses if the URL kwarg is named differently.
    tournament_url_kwarg = "slug"

    def get_tournament(self) -> Tournament:
        if not hasattr(self, "_tournament_cache"):
            slug = self.kwargs.get(self.tournament_url_kwarg)
            self._tournament_cache = get_object_or_404(Tournament, slug=slug)
        return self._tournament_cache

    def _ensure_visible_or_404(self, request) -> None:
        """Raise Http404 if the caller cannot see self.tournament.

        This is the load-bearing leak-free property: private slugs must be
        indistinguishable from nonexistent ones. Every dispatch path in
        PublicOrMemberMixin and _RoleGuardedMixin funnels through here, so
        a would-be simplification of one of them cannot accidentally relax
        the check for the other.
        """
        if not tournaments_visible_to(request.user).filter(pk=self.tournament.pk).exists():
            raise Http404


class PublicOrMemberMixin(_TournamentScopedMixin):
    """Allow only if the caller can *see* the tournament (scopes.tournaments_visible_to).

    Returns 404 — never 403 — on access denial, so private slugs do not
    leak to attackers who could otherwise distinguish "exists but forbidden"
    from "does not exist".
    """

    def dispatch(self, request, *args, **kwargs):
        self.tournament = self.get_tournament()
        self._ensure_visible_or_404(request)
        return super().dispatch(request, *args, **kwargs)


class _LeagueScopedMixin(_TournamentScopedMixin):
    """Adds ``self.get_league()`` resolving the league from a URL kwarg.

    Must combine with a visibility or role mixin (PublicOrMemberMixin,
    HostRequiredMixin, EditorRequiredMixin) that sets ``self.tournament``
    before callers access ``get_league()``. This mixin deliberately does
    NOT override dispatch — keeping it dispatch-free avoids MRO entanglement
    with the role mixins and makes it safe to drop into any order in the
    bases list.

    The URL kwarg is normalised to uppercase before the lookup so that
    ``/t/foo/leagues/ir/`` and ``/t/foo/leagues/IR/`` both resolve the
    same row (matching ``League.save()`` which uppercases on write).
    """

    #: Override in subclasses if the URL kwarg is named differently.
    league_url_kwarg = "abbrev"

    def get_league(self) -> League:
        if not hasattr(self, "_league_cache"):
            abbrev_raw = self.kwargs.get(self.league_url_kwarg, "")
            self._league_cache = get_object_or_404(
                League,
                tournament=self.tournament,
                abbrev=abbrev_raw.upper(),
            )
        return self._league_cache


class _StageScopedMixin(_LeagueScopedMixin):
    """Adds ``self.get_stage()`` resolving the stage from a URL kwarg.

    Scopes the lookup by ``league`` so a stage pk tampered into the URL
    under the wrong league abbrev returns 404, not a silent cross-league
    edit. Mirrors the queryset-scoping pattern already used in
    ``StageUpdateView``/``StageDeleteView``.

    Must combine with a visibility or role mixin (PublicOrMemberMixin,
    HostRequiredMixin, …) that sets ``self.tournament`` first.
    """

    stage_url_kwarg = "pk"

    def get_stage(self) -> Stage:
        if not hasattr(self, "_stage_cache"):
            self._stage_cache = get_object_or_404(
                Stage,
                pk=self.kwargs.get(self.stage_url_kwarg),
                league=self.get_league(),
            )
        return self._stage_cache


class _RoleGuardedMixin(_TournamentScopedMixin):
    """Shared check order for editor/host mixins.

    Subclasses implement :meth:`has_required_role` (user + tournament →
    bool). The dispatch sequence — visibility → authentication → role —
    is fixed here so subclasses cannot accidentally reorder it.
    """

    def has_required_role(self, user, tournament) -> bool:
        raise NotImplementedError

    def dispatch(self, request, *args, **kwargs):
        self.tournament = self.get_tournament()
        self._ensure_visible_or_404(request)
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        if not self.has_required_role(request.user, self.tournament):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


class LoginRequiredVisibleMixin(_RoleGuardedMixin):
    """Allow any *authenticated* caller who can see the tournament.

    Same visibility → authentication order as the role mixins (login
    redirect baked into _RoleGuardedMixin.dispatch), but with no extra
    role requirement. Use for member-facing pages that need a logged-in
    user but no host/editor privilege. Anonymous callers get a login
    redirect on visible tournaments and a 404 on private ones (so private
    slugs stay indistinguishable from nonexistent ones).
    """

    def has_required_role(self, user, tournament) -> bool:
        return True


class EditorRequiredMixin(_RoleGuardedMixin):
    """Allow if the caller can write match results (scopes.can_enter_results)."""

    def has_required_role(self, user, tournament) -> bool:
        return can_enter_results(user, tournament)


class HostRequiredMixin(_RoleGuardedMixin):
    """Allow if the caller can edit tournament config (scopes.can_edit_tournament)."""

    def has_required_role(self, user, tournament) -> bool:
        return can_edit_tournament(user, tournament)


class RegionAdminRequiredMixin(LoginRequiredMixin):
    """Login + the user administers at least one region (or is a superuser).

    For region-level actions that CREATE a tournament (tournament creation,
    CatiGoal import). There is no tournament/slug yet, so the visibility-leak
    concern that governs the tournament-scoped mixins above does not apply —
    composing with ``LoginRequiredMixin`` is correct here. Anonymous users fall
    through to its login redirect; an authenticated non-superuser who
    administers no region gets 403.
    """

    def dispatch(self, request, *args, **kwargs):
        if (
            request.user.is_authenticated
            and not request.user.is_superuser
            and not RegionAdmin.objects.filter(user=request.user).exists()
        ):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)
