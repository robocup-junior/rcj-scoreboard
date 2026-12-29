"""The site library of scoring graphs (site admins, no tournament in the URL): the list with its
tools, the editor of a library graph and "Copy". A league's own graph is edited on the Scoring
graph tab of its Ranking page (``documents.graphs.tab``)."""

from __future__ import annotations

import datetime

from django.contrib import messages
from django.db.models import Count
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext
from django.views.generic import TemplateView

from core.ids import parse_pk
from core.league_catalog import BY_KEY, CATALOG
from core.mixins import SiteAdminRequiredMixin
from core.web.library_copy import LibraryCopyView, SiteLibraryListMixin
from documents.graphs import bundled, library
from documents.graphs.library import library_rows
from documents.graphs.tab import ScoringEditorMixin
from documents.models import ScoringGraph
from documents.tabs import SITE_BASE

SITE_SCORING_GRAPHS_LIST = "scoring_graphs_site"
#: The catalog leagues a graph can be written for: the ones a host can create.
CATALOG_CHOICES = [(e.key, e.name) for e in CATALOG if e.selectable]


def league_name(kind: str) -> str:
    entry = BY_KEY.get(kind)
    return entry.name if entry else kind


def create_graph(request) -> ScoringGraph | None:
    """The "New scoring graph" form: a graph for a catalog league, starting from the bundled graph
    of that league; None (with a message) if refused."""
    name = " ".join((request.POST.get("name") or "").split())[: library.NAME_MAX]
    key = request.POST.get("catalog")
    if not name or key not in dict(CATALOG_CHOICES):
        messages.error(request, _("Give the new scoring graph a name and a league."))
        return None
    if library_rows().filter(name=name).exists():
        messages.error(
            request, _("There is already a scoring graph called %(name)s.") % {"name": name}
        )
        return None
    if name in library.bundled_names():
        messages.error(
            request,
            _("%(name)s is a bundled graph's name. Choose another name.") % {"name": name},
        )
        return None
    definition = bundled.default_definition(key)
    definition["name"] = name
    row = ScoringGraph.objects.create(
        name=name,
        league_kind=key,
        year=datetime.date.today().year,
        definition=definition,
    )
    messages.success(request, _("Created the scoring graph %(name)s.") % {"name": row.name})
    return row


class SiteGraphsView(SiteLibraryListMixin, TemplateView):
    """New graph, load the bundled ones, open one to edit, copy, delete."""

    template_name = "documents/scoring_graphs.html"
    list_key = SITE_SCORING_GRAPHS_LIST
    noun = "scoring graph"
    category_param = "catalog"
    category_label = gettext_lazy("League")
    category_field = "league_kind"
    category_multi = True

    def category_choices(self):
        return dict(CATALOG_CHOICES)

    def site_rows(self):
        return library_rows()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        everything, shown, spec, state = self.resolve_site_list()
        rows = list(shown.annotate(copy_count=Count("copies", distinct=True)))
        ctx.update(
            rows=[
                {
                    "graph": g,
                    "league_name": league_name(g.league_kind),
                    "url": reverse("documents:scoring_library_edit", kwargs={"pk": g.pk}),
                }
                for g in rows
            ],
            catalog_choices=CATALOG_CHOICES,
            selected_catalog=state.values.get("catalog", []),
            new_catalog=CATALOG_CHOICES[0][0],
            **self.site_bar_context(spec, state, shown=len(rows), total=everything.count()),
        )
        return ctx

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action == "create":
            row = create_graph(request)
            if row is not None:
                return redirect("documents:scoring_library_edit", pk=row.pk)
        elif action == "load":
            written = library.load_bundled()
            messages.success(
                request,
                _("Loaded the bundled graphs (%(count)s added or updated).") % {"count": written},
            )
        elif action == "delete":
            row = get_object_or_404(library_rows(), pk=parse_pk(request.POST.get("graph")) or 0)
            copies = library.delete_row(row)
            text = (
                ngettext(
                    "Deleted %(name)s. %(count)s league graph made from it keeps their rules.",
                    "Deleted %(name)s. %(count)s league graphs made from it keep their rules.",
                    copies,
                )
                if copies
                else _("Deleted %(name)s.")
            )
            messages.success(request, text % {"name": row.name, "count": copies})
        else:
            return HttpResponseBadRequest("Unknown action.")  # not translated: no page posts one
        return redirect("documents:scoring_library")


class LibraryCopyGraphView(LibraryCopyView):
    edit_route = "documents:scoring_library_edit"
    rows_fn = staticmethod(library_rows)
    copy_fn = staticmethod(library.copy_in_library)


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
