"""The Scoring graph tab of a Ranking page: the editor of one league's graph.

``ScoringEditorMixin`` is the rule graph editor for scoring graphs (``scope_of`` is ``ranking``);
the site library's editor uses it as is. ``ScoringGraphTabMixin`` adds what only a league's graph
has: the league switcher, the Add the missing parts button, "Try these changes" on the league's teams and the
library card (Based on, Update from library, Start from another library graph). A sport's Ranking
page mixes it into its page class (``rescue.ranking_page``, ``soccer.results.ranking_page``).
"""

from __future__ import annotations

import json

from django.contrib import messages
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect
from django.utils.functional import cached_property
from django.utils.translation import gettext as _

from core.archive import locks_tournament
from core.rule_graph import model as graph_model
from core.rule_graph import upgrade
from core.rule_graph.check import Problem, check, errors
from core.rule_graph.editor_views import EditorMixin
from documents.graphs import adopt, choices, library, overall, templates
from documents.models import ScoringGraph
from documents.ranking_page import RankingPageMixin

SCOPE = "ranking"
#: Posted actions that write the league's graph (they take the tournament lock).
WRITES = ("save", "update_library", "start_from")


class ScoringEditorMixin(EditorMixin):
    """The rule graph editor for scoring graphs: the graph's scope, its part problems, "Add the
    missing parts" and "Try these changes"."""

    extra_actions = ("sync_parts",)

    def scope_of(self, item):
        return SCOPE

    def saved_message(self):
        return _("Saved. Scores follow the new graph straight away.")

    def league_of_item(self, item):
        """The league a graph scores (``None`` for a library graph, which has no parts)."""
        return None

    def field_choices(self, item, node, graph):
        """The pick list of an ``assessed`` or ``competition`` node: the league's own items; a site
        graph's ``assessed`` node picks a site library template."""
        league = self.league_of_item(item)
        if league is None:
            if node["type"] == "assessed":
                return {"part": templates.library_choices(item, node, graph)}
            return None
        if node["type"] == "assessed":
            return {"part": choices.assessed_choices(league, node, graph)}
        if node["type"] == "competition":
            return {"part": choices.competition_choices(league, node, graph)}
        return None

    def stored_graph(self, rule_set):
        """The stored graph as the editor reads it: a typed-in score that still takes a link (an
        older graph) is upgraded (``core.rule_graph.upgrade``); the row changes on the next Save."""
        graph = super().stored_graph(rule_set)
        return upgrade.typed_in_links(graph)[0] if graph is not None else None

    def after_apply(self, item, node, graph, before):
        league = self.league_of_item(item)
        if node["type"] != "assessed":
            return []
        if league is None:
            return templates.apply_library_pick(node, graph, before)
        return choices.apply_pick(league, node, graph, before)

    def problems_of(self, item, graph):
        found = super().problems_of(item, graph)
        if item.pk is not None and (raw := super().stored_graph(item)) is not None:
            found += [
                Problem(
                    "note",
                    "typed-in-upgraded",
                    _("%(change)s Save to keep this.") % {"change": sentence},
                )
                for sentence in upgrade.typed_in_links(raw)[1]
            ]
        if league := self.league_of_item(item):
            found = [*found, *overall.part_problems(graph, overall.parts_of(league))]
            found += templates.unlinked_problems(graph, league)
        else:
            found = [*found, *templates.library_problems(graph)]
        return found

    def do_sync_parts(self, request, item, graph):
        """Add a node for every part of the league the graph lacks; shown unsaved."""
        league = self.league_of_item(item)
        if league is None:
            return HttpResponseBadRequest(_("This graph has no league."))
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
                summary=_("These changes cannot be tried yet"),
                base_hash=opened_with,
            )
        rows = [
            {**row, "changed": row["now"] != row["saved"]} for row in overall.preview(league, graph)
        ]
        return self.page(
            item,
            graph=graph,
            found=found,
            tried={"rows": rows}
            if rows
            else {"error": _("This league has no teams to try it on.")},
            base_hash=opened_with,
        )


class ScoringGraphEditMixin(RankingPageMixin, ScoringEditorMixin):
    """The editor of one league's graph (``<league pk>`` in the URL; a league the caller does not
    configure is a 404). A sport's page sets ``sport``, ``tabs`` and ``capability_sport``."""

    active_tab = "graph"
    template_name = "documents/scoring_graph_tab.html"

    @cached_property
    def graph_league(self):
        league = next((lg for lg in self.leagues if lg.pk == self.kwargs["league"]), None)
        if league is None:
            raise Http404
        return league

    @cached_property
    def item(self) -> ScoringGraph:
        """The league's own graph. A league from before graphs came with the league that has none
        yet: a Save makes it (``ensure_graph``); a read or preview POST only looks (``read_graph``)."""
        if self.request.method == "POST" and self.request.POST.get("action") in WRITES:
            return library.ensure_graph(self.graph_league)
        return library.read_graph(self.graph_league)

    def rule_set(self):
        return self.item

    def stored_graph(self, rule_set):
        """The stored graph as the league is scored with it: a node that names a template is bound
        to the league's document made from it once there is one. It is stored by the next Save."""
        graph = super().stored_graph(rule_set)
        return adopt.bind(graph, self.graph_league) if graph is not None else None

    def league_of_item(self, item):
        return self.graph_league

    def list_url(self):
        return self.graph_tab_url()

    def post(self, request, *args, **kwargs):
        """Only what writes takes the tournament lock; the pop-ups, the check and the preview read."""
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

    def update_from_library(self, request):
        try:
            graph = library.update_from_library(self.graph_league)
        except ValueError as error:
            messages.error(
                request, _("The graph was not changed: %(problem)s") % {"problem": error}
            )
        else:
            messages.success(
                request,
                _("The graph now is %(name)s, as the library has it.")
                % {"name": graph.source.name},
            )
        return redirect(request.get_full_path())

    def start_from(self, request):
        pk = request.POST.get("graph", "")
        row = next((r for r in library.rows_for(self.graph_league) if str(r.pk) == pk), None)
        if row is None:
            raise Http404
        library.copy_to_league(row, self.graph_league)
        messages.success(request, _("The graph now starts from %(name)s.") % {"name": row.name})
        return redirect(request.get_full_path())

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        item = kwargs.get("rule_set")
        if item is None:
            return ctx
        league = self.graph_league
        missing = [
            label
            for label, _status, node in overall.part_status(
                league, json.loads(kwargs["graph_text"])
            )
            if not node
        ]
        ctx.update(
            base_template="tournament/_base_tournament.html",
            start_full=True,
            graph_league=league,
            missing_parts=missing,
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


def _graph_text(league, own, *, bound=None, parts=None) -> str:
    """Where the league's graph comes from, and whether the league changed it."""
    if own.source is None:
        return _("Own graph (no library graph)")
    try:
        own_bound = bound if bound is not None else adopt.bind(own.definition, league, parts)
        same = graph_model.canonical(own_bound) == graph_model.canonical(
            adopt.bind(own.source.definition, league, parts)
        )
    except graph_model.GraphFormatError:
        same = False
    text = (
        _("Library: %(name)s (%(year)s) \u00b7 unchanged")
        if same
        else _("Library: %(name)s (%(year)s) \u00b7 changed since copied")
    )
    return text % {"name": own.source.name, "year": own.source.year}


def _problem_count(league, own, *, bound=None, parts=None) -> int:
    """The errors of the league's graph plus the notes about its parts."""
    graph = bound if bound is not None else adopt.bind(own.definition, league, parts)
    try:
        found = errors(check(graph_model.read(graph)))
    except graph_model.GraphFormatError:
        return 1
    parts = parts if parts is not None else overall.parts_of(league)
    notes = overall.part_problems(graph, parts)
    return len(found) + len(notes) + len(templates.unlinked_problems(graph, league))


class ScoringGraphListMixin(RankingPageMixin):
    """The Scoring graph tab: one row per league the caller configures, with where its graph comes
    from, whether it checks out, and Edit."""

    http_method_names = ["get", "head", "options"]  # only the league editor takes graph POSTs
    active_tab = "graph"
    template_name = "documents/scoring_graph_list.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        shown = self.filtered(ctx)
        own = library.read_graphs(shown)
        rows = []
        for league in shown:
            parts = overall.parts_of(league)
            bound = adopt.bind(own[league.pk].definition, league, parts)
            rows.append(
                {
                    "league": league,
                    "graph": _graph_text(league, own[league.pk], bound=bound, parts=parts),
                    "problems": _problem_count(league, own[league.pk], bound=bound, parts=parts),
                    "edit_url": self.graph_tab_url(league),
                }
            )
        ctx["cards"] = rows
        ctx["rows"] = rows
        return ctx
