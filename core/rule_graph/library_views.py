"""The page of a site library of rule graphs."""

from django.contrib import messages
from django.db.models import Count
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.generic import TemplateView

from core.ids import parse_pk
from core.mixins import SiteAdminRequiredMixin
from core.rule_graph.library import GraphLibrary
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    multi_cleaner,
    resolve_filters,
)


class GraphLibraryView(SiteAdminRequiredMixin, TemplateView):
    """The saved filter bar (name, league) over the rows, and the actions New, Load the bundled
    ones and Delete."""

    library: GraphLibrary
    list_route = ""
    edit_route = ""
    copy_route = ""
    #: The list's name in the saved filters, and its league filter: the query parameter, the
    #: column it reads and the leagues (value, label).
    list_key = ""
    league_param = ""
    league_column = ""
    leagues: list[tuple[str, str]] = []
    #: The hidden input that carries the row to delete.
    row_param = ""

    def league_name(self, row) -> str:
        return dict(self.leagues)[getattr(row, self.league_column)]

    def create(self, request):
        """The posted new row, or None after a message that says why there is none."""
        raise NotImplementedError

    def kept(self, copies: int) -> str:
        """What the ``copies`` of a deleted row keep, for the message."""
        raise NotImplementedError

    def get_context_data(self, **kwargs):
        leagues = dict(self.leagues)
        spec = FilterSpec(
            key=self.list_key,
            fields={"q": clean_text, self.league_param: multi_cleaner(set(leagues))},
            multi=frozenset({self.league_param}),
        )
        state = resolve_filters(self.request, None, spec)
        everything = shown = self.library.rows()
        if "q" in state.values:
            shown = shown.filter(name__icontains=state.values["q"])
        picked = state.values.get(self.league_param, [])
        if picked:
            shown = shown.filter(**{f"{self.league_column}__in": picked})
        rows = [
            {
                "row": row,
                "league": self.league_name(row),
                "url": reverse(self.edit_route, kwargs={"pk": row.pk}),
            }
            for row in shown.annotate(copy_count=Count("copies", distinct=True))
        ]
        return super().get_context_data(
            **kwargs,
            rows=rows,
            copy_route=self.copy_route,
            league_choices=self.leagues,
            selected_leagues=picked,
            **filter_bar_context(
                spec,
                state,
                shown=len(rows),
                total=everything.count(),
                noun=self.library.noun,
                choices=((self.league_param, "League", leagues),),
            ),
        )

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action == "create":
            row = self.create(request)
            if row is not None:
                return redirect(self.edit_route, pk=row.pk)
        elif action == "load":
            written = self.library.load_bundled()
            messages.success(
                request,
                f"Loaded the bundled {self.library.bundled_noun}s ({written} added or updated).",
            )
        elif action == "delete":
            row = get_object_or_404(
                self.library.rows(), pk=parse_pk(request.POST.get(self.row_param))
            )
            copies = self.library.delete(row)
            kept = f" {copies} {self.kept(copies)}" if copies else ""
            messages.success(request, f"Deleted {row.name}.{kept}")
        else:
            return HttpResponseBadRequest("Unknown action.")
        return redirect(self.list_route)
