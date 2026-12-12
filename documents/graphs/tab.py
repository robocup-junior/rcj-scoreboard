"""The Scoring graph tab of a Ranking page: the editor of one league's graph.

``ScoringEditorMixin`` is the rule graph editor for scoring graphs (``scope_of`` is ``ranking``);
the site library's editor uses it as is. ``ScoringGraphTabMixin`` adds what only a league's graph
has: the league switcher, the League parts card, "Try these changes" on the league's teams and the
library card (Based on, Update from library, Start from another library graph). A sport's Ranking
page mixes it into its page class (``rescue.ranking_page``, ``soccer.results.ranking_page``).
"""

from __future__ import annotations

import json

from django.contrib import messages
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect
from django.utils.functional import cached_property

from core.archive import locks_tournament
from core.rule_graph import model as graph_model
from core.rule_graph.check import errors
from core.rule_graph.editor_views import STALE, EditorMixin
from core.rule_graph.model import content_hash
from documents.graphs import choices, library, overall
from documents.models import ScoringGraph
from documents.ranking_page import RankingPageMixin

SCOPE = "ranking"
#: Posted actions that write the league's graph (they take the tournament lock).
WRITES = ("save", "update_library", "start_from")
#: ``overall.part_status`` of a league part the graph has no node for.
MISSING = "missing from the graph"


class ScoringEditorMixin(EditorMixin):
    """The rule graph editor for scoring graphs: the graph's scope, its part problems, "Add the
    missing parts" and "Try these changes"."""

    extra_actions = ("sync_parts",)

    def scope_of(self, item):
        return SCOPE

    def saved_message(self):
        return "Saved. Scores follow the new graph straight away."

    def league_of_item(self, item):
        """The league a graph scores (``None`` for a library graph, which has no parts)."""
        return None

    def field_choices(self, item, node, graph):
        """The pick list of an ``assessed`` or ``competition`` node: the league's own items."""
        league = self.league_of_item(item)
        if league is None:
            return None
        if node["type"] == "assessed":
            return {"part": choices.assessed_choices(league, node, graph)}
        if node["type"] == "competition":
            return {"part": choices.competition_choices(league, node, graph)}
        return None

    def after_apply(self, item, node, graph, before):
        league = self.league_of_item(item)
        if league is None or node["type"] != "assessed":
            return []
        return choices.apply_pick(league, node, graph, before)

    def problems_of(self, item, graph):
        found = super().problems_of(item, graph)
        if league := self.league_of_item(item):
            found = [*found, *overall.part_problems(graph, overall.parts_of(league))]
        return found

    def do_sync_parts(self, request, item, graph):
        """Add a node for every part of the league the graph lacks; shown unsaved."""
        league = self.league_of_item(item)
        if league is None:
            return HttpResponseBadRequest("This graph has no league.")
        graph = overall.sync_parts(graph, overall.parts_of(league))
        return self.page(item, graph=graph, base_hash=request.POST.get("base_hash", ""))

    def do_try(self, request, item, graph):
        """The league's teams scored with the draft graph beside the saved one."""
        league = self.league_of_item(item)
        graph_model.normalize_binds(graph)
        found = self.problems_of(item, graph)
        opened_with = request.POST.get("base_hash", "")
        if errors(found) or league is None:
            return self.page(
                item,
                graph=graph,
                found=found,
                status=400,
                summary="These changes cannot be tried yet",
                base_hash=opened_with,
            )
        rows = [
            {**row, "changed": row["now"] != row["saved"]} for row in overall.preview(league, graph)
        ]
        return self.page(
            item,
            graph=graph,
            found=found,
            tried={"rows": rows} if rows else {"error": "This league has no teams to try it on."},
            base_hash=opened_with,
        )


class ScoringGraphTabMixin(RankingPageMixin, ScoringEditorMixin):
    """The tab: one league's graph at a time (``?league=``, default the first league the caller
    configures). A sport's page sets ``sport``, ``tabs`` and ``capability_sport``."""

    active_tab = "graph"
    template_name = "documents/scoring_graph_tab.html"

    @cached_property
    def graph_league(self):
        """The league shown: ``?league=`` when the caller configures it (else 404), else the first."""
        raw = self.request.GET.get("league") or self.request.POST.get("league")
        if raw is None:
            return self.leagues[0] if self.leagues else None
        league = next((lg for lg in self.leagues if str(lg.pk) == raw), None)
        if league is None:
            raise Http404
        return league

    @cached_property
    def item(self) -> ScoringGraph:
        """The league's own graph, else an unsaved one holding what the league is scored with now
        (``overall.graph_of``): a read writes nothing. The row is made by the first Save, "Start
        from another library graph" or "Update from library"."""
        league = self.graph_league
        settings = getattr(league, "ranking_settings", None)
        if settings is not None and settings.scoring_graph is not None:
            return settings.scoring_graph
        return ScoringGraph(
            tournament=self.tournament,
            source=library.start_row(league),
            league_kind=library.kind_of(league),
            name=f"{league.name} · scoring graph",
            definition=overall.graph_of(league),
        )

    def rule_set(self):
        return self.item

    def league_of_item(self, item):
        return self.graph_league

    def list_url(self):
        return self.request.path + f"?league={self.graph_league.pk}"

    def get(self, request, *args, **kwargs):
        if self.graph_league is None:
            ctx = self.get_context_data()
            self.filtered(ctx)
            ctx["cards"] = []
            self.template_name = "ranking/base.html"
            return self.render_to_response(ctx)
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        """Only what writes takes the tournament lock; the pop-ups, the check and the preview read."""
        if self.graph_league is None:
            raise Http404
        if request.POST.get("action") in WRITES:
            return self.locked_post(request, *args, **kwargs)
        return ScoringEditorMixin.post(self, request, *args, **kwargs)

    @locks_tournament
    def locked_post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action == "update_library":
            return self.update_from_library(request)
        if action == "start_from":
            return self.start_from(request)
        return ScoringEditorMixin.post(self, request, *args, **kwargs)

    def do_save(self, request, item, graph):
        """The first Save of a league with no graph row of its own makes the row (under the
        tournament lock); nothing is made when the draft is refused or changes nothing."""
        if item.pk is not None:
            return super().do_save(request, item, graph)
        base = request.POST.get("base_hash", "")
        graph_model.normalize_binds(graph)
        found = self.problems_of(item, graph)
        if base != content_hash(item.definition):
            return self.page(item, graph=graph, status=400, page_errors=[STALE], base_hash=base)
        if errors(found):
            return self.page(item, graph=graph, status=400, found=found, base_hash=base)
        if graph_model.canonical(graph) == graph_model.canonical(item.definition):
            messages.info(request, "Nothing to save: there are no changes.")
        else:
            library.store_graph(self.graph_league, graph, source=item.source)
            messages.success(request, self.saved_message())
        return redirect(request.get_full_path())

    def update_from_library(self, request):
        try:
            graph = library.update_from_library(self.graph_league)
        except ValueError as error:
            messages.error(request, f"The graph was not changed: {error}")
        else:
            messages.success(
                request, f"The graph now is {graph.source.name}, as the library has it."
            )
        return redirect(request.get_full_path())

    def start_from(self, request):
        pk = request.POST.get("graph", "")
        row = next((r for r in library.rows_for(self.graph_league) if str(r.pk) == pk), None)
        if row is None:
            raise Http404
        try:
            library.copy_to_league(row, self.graph_league)
        except library.UnusableGraph as error:
            messages.error(request, f"{row.name} cannot score {self.graph_league.abbrev}: {error}")
        else:
            messages.success(request, f"The graph now starts from {row.name}.")
        return redirect(request.get_full_path())

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        item = kwargs.get("rule_set")
        if item is None:
            return ctx
        league = self.graph_league
        parts = [
            {"label": label, "status": status, "node": node, "ok": status == "counts"}
            for label, status, node in overall.part_status(league, json.loads(kwargs["graph_text"]))
        ]
        ctx.update(
            base_template="tournament/_base_tournament.html",
            start_full=True,
            graph_league=league,
            league_links=[
                {
                    "league": lg,
                    "active": lg.pk == league.pk,
                    "url": f"{self.request.path}?league={lg.pk}",
                }
                for lg in self.leagues
            ]
            if len(self.leagues) > 1
            else [],
            league_parts=parts,
            missing_parts=[p["label"] for p in parts if p["status"] == MISSING],
            can_preview=not self.tournament.is_archived,
            source=item.source,
            other_rows=[
                (r.pk, f"{r.name} ({r.year})")
                for r in library.rows_for(league)
                if r.pk != item.source_id
            ],
            writable=not self.tournament.is_archived,
            score_error=overall.evaluate(league).error,
        )
        return ctx
