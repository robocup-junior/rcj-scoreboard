"""The site library of scoring graphs (site admins, no tournament in the URL): the list with its
tools, the editor of a library graph and "Copy". A league's own graph is edited on the Scoring
graph tab of its Ranking page (``documents.graphs.tab``)."""

from __future__ import annotations

import datetime

from django.contrib import messages
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.generic import TemplateView

from core.league_catalog import BY_KEY, CATALOG
from core.mixins import SiteAdminRequiredMixin
from core.rule_graph.library_views import GraphLibraryView
from core.web.library_views import LibraryCopyView
from documents.graphs import bundled
from documents.graphs.library import LIBRARY, NAME_MAX
from documents.graphs.tab import ScoringEditorMixin
from documents.models import ScoringGraph
from documents.tabs import SITE_BASE

#: The catalog leagues a graph can be written for: the ones a host can create.
CATALOG_CHOICES = [(e.key, e.name) for e in CATALOG if e.selectable]


def league_name(kind: str) -> str:
    entry = BY_KEY.get(kind)
    return entry.name if entry else kind


class SiteGraphsView(GraphLibraryView):
    library = LIBRARY
    list_route = "documents:scoring_library"
    edit_route = "documents:scoring_library_edit"
    copy_route = "documents:scoring_library_copy"
    extra_context = {"list_title": "Scoring graphs"}
    template_name = "documents/scoring_graphs.html"
    list_key = "scoring_graphs_site"
    league_param, league_column, leagues = "catalog", "league_kind", CATALOG_CHOICES
    row_param = "graph"

    def league_name(self, row):
        return league_name(row.league_kind)

    def create(self, request):
        """A graph for a catalog league, starting from the bundled graph of that league."""
        name = " ".join((request.POST.get("name") or "").split())[:NAME_MAX]
        key = request.POST.get("catalog")
        if not name or key not in dict(CATALOG_CHOICES):
            messages.error(request, "Give the new scoring graph a name and a league.")
            return None
        if refusal := LIBRARY.refusal(name):
            messages.error(request, refusal)
            return None
        row = ScoringGraph.objects.create(
            name=name,
            league_kind=key,
            year=datetime.date.today().year,
            definition={**bundled.default_definition(key), "name": name},
        )
        messages.success(request, f"Created the scoring graph {row.name}.")
        return row

    def kept(self, copies):
        one = copies == 1
        return (
            f"league graph{'' if one else 's'} made from it keep{'s' if one else ''} their rules."
        )


class LibraryCopyGraphView(LibraryCopyView):
    library = LIBRARY
    edit_route = "documents:scoring_library_edit"


class ScoringLibraryEditView(SiteAdminRequiredMixin, ScoringEditorMixin, TemplateView):
    """A library graph: saving changes it only."""

    problem_card = False
    template_name = "documents/scoring_graph_editor.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(base_template=SITE_BASE, **kwargs)
        if (item := kwargs.get("rule_set")) is not None:
            ctx["league_name"] = league_name(item.league_kind)
        return ctx

    def rule_set(self):
        return get_object_or_404(
            ScoringGraph, pk=self.kwargs["pk"], tournament__isnull=True, archived=False
        )

    def list_url(self):
        return reverse("documents:scoring_library")
