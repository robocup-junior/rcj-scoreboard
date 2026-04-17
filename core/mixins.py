"""Django class-based-view mixins that consume core.scopes.

Check order is **visibility → authentication → authorisation**.
Doing auth before visibility would leak private-slug existence to
an unauthenticated visitor (they would see a login redirect only for
slugs that exist; a 404 for others).
"""

from django.http import Http404
from django.shortcuts import get_object_or_404

from core.models import Tournament
from core.scopes import tournaments_visible_to


class _TournamentScopedMixin:
    """Shared plumbing: resolve ``self.tournament`` from the URL slug."""

    #: Override in subclasses if the URL kwarg is named differently.
    tournament_url_kwarg = "slug"

    def get_tournament(self) -> Tournament:
        if not hasattr(self, "_tournament_cache"):
            slug = self.kwargs.get(self.tournament_url_kwarg)
            self._tournament_cache = get_object_or_404(Tournament, slug=slug)
        return self._tournament_cache


class PublicOrMemberMixin(_TournamentScopedMixin):
    """Allow only if the caller can *see* the tournament (scopes.tournaments_visible_to).

    Returns 404 — never 403 — on access denial, so private slugs do not
    leak to attackers who could otherwise distinguish "exists but forbidden"
    from "does not exist".
    """

    def dispatch(self, request, *args, **kwargs):
        self.tournament = self.get_tournament()
        if not tournaments_visible_to(request.user).filter(pk=self.tournament.pk).exists():
            raise Http404
        return super().dispatch(request, *args, **kwargs)


# Placeholders — full implementations land in Task 5.
class EditorRequiredMixin(_TournamentScopedMixin):
    pass


class HostRequiredMixin(_TournamentScopedMixin):
    pass
