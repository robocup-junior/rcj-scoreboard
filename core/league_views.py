"""HTML class-based views for League + Stage CRUD (issue #11).

Mirrors the structure of ``core.tournament_views``: mutating views
use ``HostRequiredMixin``, read views use ``PublicOrMemberMixin``.
Each league-specific view composes ``_LeagueScopedMixin`` to resolve
``self.get_league()`` from the ``<abbrev>`` URL kwarg.
"""

from django.http import HttpResponse
from django.views import View
from django.views.generic import ListView

from core.mixins import PublicOrMemberMixin
from core.scopes import can_edit_tournament
from core.tournament_views import _nav_items


class LeagueListView(PublicOrMemberMixin, ListView):
    """Reorderable list of leagues in a tournament.

    Read-gated: visible to anyone who can see the tournament (public +
    members). Drag-drop reorder chrome and create/edit/delete buttons
    are template-gated on ``can_edit``.
    """

    template_name = "league/list.html"
    context_object_name = "leagues"

    def get_queryset(self):
        return self.tournament.leagues.order_by("order", "name")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx


class _Stub(View):
    """Placeholder while the rest of #11's views are filled in task-by-task.

    Removed in Task 15 once all real views exist.
    """

    def get(self, request, *args, **kwargs):
        return HttpResponse("stub", status=501)

    post = get
