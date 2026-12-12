"""Pages of the scoring graphs: the tournament's Scoring graphs tab (its copies and the library),
the site library, and the editor of a copy or of a library original. List and editor follow the
Rescue rule sets (``rescue.rules.views``)."""

from __future__ import annotations

import datetime
import json

from django.contrib import messages
from django.db.models import Count
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin
from core.roles import Cap
from core.rule_graph import model as graph_model
from core.rule_graph.check import errors
from core.rule_graph.editor_views import EditorMixin
from core.scopes import leagues_for
from core.shorturl import SiteAdminRequiredMixin
from core.web.library_copy import LibraryCopyView
from core.web.nav import append_next, safe_next_url
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    multi_cleaner,
    resolve_filters,
)
from documents.graphs import library, overall, rubric
from documents.graphs.library import library_rows
from documents.hub import DocumentsTabMixin
from documents.models import Document, ScoringGraph
from documents.tabs import SITE_BASE, TOURNAMENT_BASE
from interviews.models import Interview

SCORING_GRAPHS_LIST = "scoring_graphs"
SITE_SCORING_GRAPHS_LIST = "scoring_graphs_site"
#: The kinds a person makes and copies by hand; Overall graphs are built from a league's parts.
KIND_CHOICES = [(k, label) for k, label in ScoringGraph.Kind.choices]
NEW_KINDS = [(k, label) for k, label in KIND_CHOICES if k != ScoringGraph.Kind.OVERALL]


def configurable(request, tournament) -> set[int]:
    """The ids of the tournament's leagues the caller may configure (any sport)."""
    return set(
        leagues_for(request.user, tournament, Cap.LEAGUE_CONFIGURE).values_list("pk", flat=True)
    )


def may_change(request, graph) -> bool:
    """Whether the caller configures every league ``graph`` scores (a committee of one sport must
    not change another sport's scores); a graph nobody uses is free."""
    return library.league_ids_of(graph) <= configurable(request, graph.tournament)


def posted_pk(request) -> int:
    """The posted ``graph`` id; 0 (no such row, so a 404) for anything that is not a number."""
    value = request.POST.get("graph", "")
    return int(value) if value.isascii() and value.isdigit() else 0


def create_graph(request, tournament, kind: str | None = None) -> ScoringGraph | None:
    """The "New scoring graph" form: an empty graph of a kind; None (with a message) if refused."""
    name = " ".join((request.POST.get("name") or "").split())[: library.NAME_MAX]
    kind = kind or request.POST.get("kind")
    if not name or kind not in dict(NEW_KINDS):
        messages.error(request, "Give the new scoring graph a name and a kind.")
        return None
    if ScoringGraph.objects.filter(tournament=tournament, name=name, archived=False).exists():
        messages.error(request, f"There is already a scoring graph called {name}.")
        return None
    if tournament is None and name in library.bundled_names():
        messages.error(request, f"{name} is a bundled graph's name. Choose another name.")
        return None
    row = ScoringGraph.objects.create(
        tournament=tournament,
        name=name,
        kind=kind,
        year=datetime.date.today().year,
        definition=graph_model.empty_graph(kind, name),
    )
    messages.success(request, f"Created the scoring graph {row.name}.")
    return row


class GraphListMixin:
    """The list of the tournament's tab (its copies, then the library) and of the site library
    page (``tournament_scope`` None)."""

    template_name = "documents/scoring_graphs.html"
    tournament_scope = None

    def filter_state(self, key):
        spec = FilterSpec(
            key=key,
            fields={"q": clean_text, "kind": multi_cleaner(set(dict(KIND_CHOICES)))},
            multi=frozenset({"kind"}),
        )
        return spec, resolve_filters(self.request, self.tournament_scope, spec)

    def narrow(self, rows, state):
        if "q" in state.values:
            rows = rows.filter(name__icontains=state.values["q"])
        if "kind" in state.values:
            rows = rows.filter(kind__in=state.values["kind"])
        return rows

    def bar(self, spec, state, shown, total):
        return {
            "kind_choices": KIND_CHOICES,
            "selected_kinds": state.values.get("kind", []),
            **filter_bar_context(
                spec,
                state,
                shown=shown,
                total=total,
                noun="scoring graph",
                choices=(("kind", "Kind", dict(KIND_CHOICES)),),
            ),
        }

    def tournament_context(self):
        tournament = self.tournament_scope
        if not library_rows().exists():
            library.load_bundled()  # a fresh site: the bundled graphs are there to copy
        spec, state = self.filter_state(SCORING_GRAPHS_LIST)
        everything = ScoringGraph.objects.filter(tournament=tournament, archived=False)
        copies = {r.source_id: r for r in everything if r.source_id}
        rows = list(self.narrow(everything, state).select_related("source"))
        shown_library = list(self.narrow(library_rows(), state))
        here = self.request.get_full_path()
        return {
            "rows": [
                {
                    "graph": r,
                    "url": append_next(self.edit_url(r), here),
                    "users": library.used_by(r),
                    "can_update": bool(r.source_id) or r.ranking_settings.exists(),
                }
                for r in rows
            ],
            "library": [
                {
                    "graph": g,
                    "copy": copies.get(g.pk),
                    "copy_url": append_next(self.edit_url(copies[g.pk]), here)
                    if g.pk in copies
                    else "",
                    "original_url": reverse("documents:scoring_library_edit", kwargs={"pk": g.pk}),
                }
                for g in shown_library
            ],
            "archived": tournament.is_archived,
            **self.bar(spec, state, len(rows), everything.count()),
        }

    def site_context(self):
        spec, state = self.filter_state(SITE_SCORING_GRAPHS_LIST)
        rows = list(
            self.narrow(library_rows(), state).annotate(copy_count=Count("copies", distinct=True))
        )
        return {
            "site_rows": [
                {
                    "graph": g,
                    "url": reverse("documents:scoring_library_edit", kwargs={"pk": g.pk}),
                }
                for g in rows
            ],
            **self.bar(spec, state, len(rows), library_rows().count()),
        }

    def list_context(self):
        base = {"scope": self.tournament_scope, "new_kinds": NEW_KINDS, "new_kind": "document"}
        if self.tournament_scope is None:
            return {**base, **self.site_context()}
        return {**base, **self.tournament_context()}

    def apply_action(self, request, back):
        """A posted action of the tournament's list (create, copy_library, copy, update, delete);
        ``back`` is the response that shows the list again."""
        action = request.POST.get("action", "create")
        pk = posted_pk(request)
        if action == "create":
            create_graph(request, self.tournament)
            return back
        if action == "copy_library":
            site = get_object_or_404(library_rows(), pk=pk)
            copy = library.copy_to_tournament([site], self.tournament)[0]
            messages.success(request, f"Copied {site.name} as {copy.name}.")
            return back
        row = get_object_or_404(ScoringGraph, pk=pk, tournament=self.tournament, archived=False)
        if action in ("update", "delete") and not may_change(request, row):
            raise Http404
        if action == "copy":
            copy = library.copy_one(row, self.tournament, link=False)
            copy.source = row.source
            copy.save(update_fields=["source"])
            messages.success(request, f"Copied as {copy.name}.")
        elif action == "update":
            if row.source is None and not row.ranking_settings.exists():
                raise Http404
            library.update_from_library(row)
            messages.success(
                request, f"{row.name} now has the library's graph. Nothing else was changed."
            )
        elif action == "delete":
            if users := library.used_by(row):
                messages.error(
                    request, f"{row.name} is used by {', '.join(users)} and cannot be deleted."
                )
            else:
                row.delete()
                messages.success(request, "Scoring graph deleted.")
        else:
            raise Http404
        return back


class TournamentGraphsView(
    TournamentLockedPostMixin, GraphListMixin, DocumentsTabMixin, TemplateView
):
    """The Scoring graphs tab of Documents: this tournament's graphs and the library."""

    required_caps = Cap.LEAGUE_CONFIGURE
    active_tab = "scoring"

    @property
    def tournament_scope(self):
        return self.tournament

    def edit_url(self, row):
        return reverse(
            "documents:scoring_graph_edit", kwargs={"slug": self.tournament.slug, "pk": row.pk}
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(self.list_context(), base_template=TOURNAMENT_BASE)
        return ctx

    def locked_post(self, request, *args, **kwargs):
        return self.apply_action(request, redirect(request.get_full_path()))


class SiteGraphsView(SiteAdminRequiredMixin, GraphListMixin, TemplateView):
    """The site library: new graph, load the bundled ones, open one to edit."""

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(self.list_context(), base_template=SITE_BASE)
        return ctx

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action == "create":
            row = create_graph(request, None)
            if row is not None:
                return redirect("documents:scoring_library_edit", pk=row.pk)
        elif action == "load":
            written = library.load_bundled()
            messages.success(request, f"Loaded the bundled graphs ({written} added or updated).")
        else:
            return HttpResponseBadRequest("Unknown action.")
        return redirect("documents:scoring_library")


class LibraryCopyGraphView(LibraryCopyView):
    edit_route = "documents:scoring_library_edit"

    def rows(self):
        return library_rows()

    def copy(self, row):
        return library.copy_in_library(row)


class ScoringEditorMixin(EditorMixin):
    """The rule graph editor for scoring graphs: who uses the graph, "Try these changes" for
    teams, and the League parts card of an Overall graph."""

    template_name = "documents/scoring_graph_editor.html"
    extra_actions = ("sync_parts",)

    def scope_of(self, item):
        return item.kind

    def used_by_names(self, item):
        return library.used_by(item)

    def saved_message(self):
        return "Saved. Scores follow the new graph straight away."

    @staticmethod
    def league_of(item):
        settings = item.ranking_settings.select_related("league").first()
        return settings.league if settings else None

    def problems_of(self, item, graph):
        found = super().problems_of(item, graph)
        if item.kind == ScoringGraph.Kind.OVERALL and (league := self.league_of(item)):
            found = [*found, *overall.part_problems(graph, overall.parts_of(league))]
        return found

    def can_preview(self, item) -> bool:
        return not item.is_library and item.kind != ScoringGraph.Kind.OVERALL

    def preview_rows(self, item, graph) -> dict:
        """Each team of each document (or interview) that uses the graph, scored with the draft
        graph beside the saved one."""
        users = (
            item.documents.all()
            if item.kind == ScoringGraph.Kind.DOCUMENT
            else item.interviews.all()
        )
        rows = []
        for user in users.select_related("league"):
            before = {r["team"].pk: r["score"] for r in rubric.preview(user, None)}
            for r in rubric.preview(user, graph):
                was = before.get(r["team"].pk)
                rows.append(
                    {
                        "team": f"{user.league.abbrev}: {user.name} · {r['team']}",
                        "after": r["score"],
                        "before": was,
                        "changed": was != r["score"],
                    }
                )
        return {"rows": rows}

    def do_try(self, request, item, graph):
        graph_model.normalize_binds(graph)
        found = self.problems_of(item, graph)
        opened_with = request.POST.get("base_hash", "")
        if errors(found):
            return self.page(
                item,
                graph=graph,
                found=found,
                status=400,
                summary="These changes cannot be tried yet",
                base_hash=opened_with,
            )
        tried = self.preview_rows(item, graph) if self.can_preview(item) else None
        return self.page(
            item,
            graph=graph,
            found=found,
            tried=tried
            if tried and tried["rows"]
            else {"error": "No team is scored with this graph yet."},
            base_hash=opened_with,
        )

    def do_sync_parts(self, request, item, graph):
        """Add a node for every part of the league the graph lacks; shown unsaved."""
        league = self.league_of(item)
        if league is None:
            return HttpResponseBadRequest("This graph is not a league's Overall graph.")
        graph = overall.sync_parts(graph, overall.parts_of(league))
        return self.page(item, graph=graph, base_hash=request.POST.get("base_hash", ""))

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        item = kwargs.get("rule_set")
        if item is not None:
            ctx["can_preview"] = self.can_preview(item)
            if item.kind == ScoringGraph.Kind.OVERALL and (league := self.league_of(item)):
                ctx["league"] = league
                ctx["league_parts"] = overall.part_status(league, json.loads(kwargs["graph_text"]))
        return ctx


class ScoringGraphEditView(
    TournamentLockedPostMixin, ScoringEditorMixin, CapabilityRequiredMixin, TemplateView
):
    """A tournament's scoring graph."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def post(self, request, *args, **kwargs):
        """Only save and try take the tournament lock; the pop-ups and the check read only."""
        if request.POST.get("action") in ("save", "try"):
            return super().post(request, *args, **kwargs)
        return ScoringEditorMixin.post(self, request, *args, **kwargs)

    def rule_set(self):
        graph = get_object_or_404(
            ScoringGraph, pk=self.kwargs["pk"], tournament=self.tournament, archived=False
        )
        if not may_change(self.request, graph):
            raise Http404
        return graph

    def list_url(self):
        return reverse("documents:scoring_graphs", kwargs={"slug": self.tournament.slug})

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(tournament=self.tournament, base_template=TOURNAMENT_BASE)
        return ctx


class ScoringLibraryEditView(SiteAdminRequiredMixin, ScoringEditorMixin, TemplateView):
    """A library original: saving changes it only."""

    def get_context_data(self, **kwargs):
        return super().get_context_data(base_template=SITE_BASE, **kwargs)

    def rule_set(self):
        return get_object_or_404(
            ScoringGraph, pk=self.kwargs["pk"], tournament__isnull=True, archived=False
        )

    def list_url(self):
        return reverse("documents:scoring_library")


class ScoringGraphOpenView(TournamentLockedPostMixin, CapabilityRequiredMixin, View):
    """ "Edit graph" on a document, an interview or a league's Ranking page: opens the tournament's
    graph, making and linking the copy of the default one when there is none yet."""

    http_method_names = ["post", "options"]
    required_caps = Cap.LEAGUE_CONFIGURE

    def locked_post(self, request, *args, **kwargs):
        kind, pk = kwargs["kind"], kwargs["pk"]
        if kind == ScoringGraph.Kind.DOCUMENT:
            item = get_object_or_404(Document, pk=pk, league__tournament=self.tournament)
        elif kind == ScoringGraph.Kind.INTERVIEW:
            item = get_object_or_404(Interview, pk=pk, league__tournament=self.tournament)
        elif kind == ScoringGraph.Kind.OVERALL:
            item = get_object_or_404(self.tournament.leagues, pk=pk)
        else:
            messages.error(request, "There is no graph to edit there.")
            return redirect("documents:scoring_graphs", slug=self.tournament.slug)
        league = item if kind == ScoringGraph.Kind.OVERALL else item.league
        if league.pk not in configurable(request, self.tournament):
            raise Http404
        graph = library.ensure_copy(item)
        url = reverse(
            "documents:scoring_graph_edit", kwargs={"slug": self.tournament.slug, "pk": graph.pk}
        )
        return redirect(append_next(url, safe_next_url(request)))
