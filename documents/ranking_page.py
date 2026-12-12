"""What the Ranking pages of the sports share: committee and host only, one league filter saved
per sport, the tab bar, and settings that save as you change them.

A sport's page (``rescue.ranking_page``, ``soccer.results.ranking_page``) sets ``sport``, ``tabs`` and
``active_tab`` and handles its own POST actions through ``act``. Nothing here is public, and an
archived tournament is read-only (``core.archive.locks_tournament``).
"""

from django.contrib import messages
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.functional import cached_property

from core.archive import locks_tournament
from core.mixins import CapabilityRequiredMixin
from core.roles import Cap
from core.scopes import leagues_for
from core.sports import RANKING_LIST
from core.web.picklists import league_filter_groups
from core.web.saved_filters import (
    FilterSpec,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
    sport_key,
)
from core.web.ui import tab_items
from documents.graphs import overall, rubric
from documents.models import ScoringGraph
from documents.scoring import counting_documents


class RankingPageMixin(CapabilityRequiredMixin):
    required_caps = Cap.LEAGUE_CONFIGURE
    #: ``League.Type`` value of the sport; the page sets ``capability_sport`` to the same.
    sport = ""
    #: ``(key, label, url name)`` of the sport's tabs.
    tabs = ()
    active_tab = "overall"

    @cached_property
    def leagues(self) -> list:
        """The sport's leagues the caller configures, in league order."""
        return list(
            leagues_for(
                self.request.user, self.tournament, Cap.LEAGUE_CONFIGURE, self.sport
            ).order_by("order", "name")
        )

    def filtered(self, ctx) -> list:
        """The leagues the saved filter keeps; adds the filter bar to ``ctx``."""
        spec = FilterSpec(
            key=sport_key(RANKING_LIST, self.sport),
            fields={
                "league": leagues_cleaner(self.tournament, within={lg.pk for lg in self.leagues})
            },
            multi=frozenset({"league"}),
        )
        state = resolve_filters(self.request, self.tournament, spec)
        chosen = {league.pk for league in state.values.get("league", [])}
        shown = [lg for lg in self.leagues if not chosen or lg.pk in chosen]
        ctx.update(
            {
                "league_groups": league_filter_groups(self.leagues),
                "selected_leagues": sorted(chosen),
                **filter_bar_context(
                    spec, state, shown=len(shown), total=len(self.leagues), noun="league"
                ),
            }
        )
        return shown

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tabs"] = tab_items(self.request, self.tabs, self.active_tab, slug=self.tournament.slug)
        ctx["tournament"] = self.tournament
        ctx["sport"] = self.sport
        return ctx

    # -- saving ------------------------------------------------------------------------------

    def league_of(self, request):
        """The posted league, when the caller configures it."""
        league = next((lg for lg in self.leagues if str(lg.pk) == request.POST.get("league")), None)
        if league is None:
            raise Http404
        return league

    def act(self, request, action, league) -> tuple[str | None, str]:
        """Do the POST ``action`` on ``league``: ``(error or None, confirmation text)``. A sport
        adds its own actions."""
        raise Http404

    def overall_graph_card(self, league) -> dict:
        """What ``ranking/_scoring_graph_card.html`` shows of the league's Overall graph: its
        parts with their status, weight and normalization, the problems of the graph and the
        button that opens its editor."""
        parts = overall.parts_of(league)
        graph = overall.graph_of(league)
        weights = overall.part_weights(graph, parts)
        status = overall.part_status(league, graph, parts)
        rows = [
            {
                "label": label,
                "status": text,
                **vars(weights[parts[i].key] if i < len(parts) else overall.PartWeight()),
            }
            for i, (label, text) in enumerate(status)
        ]
        return {
            "league": league,
            "rows": rows,
            "problems": [p.message for p in overall.part_problems(graph, parts)],
            "open_url": reverse(
                "documents:scoring_graph_open",
                kwargs={
                    "slug": self.tournament.slug,
                    "kind": ScoringGraph.Kind.OVERALL,
                    "pk": league.pk,
                },
            ),
        }

    @locks_tournament
    def post(self, request, *args, **kwargs):
        action = request.POST.get("action") or ""
        league = self.league_of(request) if request.POST.get("league") else None
        error, text = self.act(request, action, league)
        if "application/json" in request.headers.get("Accept", ""):
            if error:
                return JsonResponse({"error": error}, status=400)
            return JsonResponse({"message": text or "Saved", "text": text})
        if error:
            messages.error(request, f"{error} Nothing was saved.")
        else:
            messages.success(request, text or "Saved.")
        return redirect(request.get_full_path())


class DocumentsTabMixin(RankingPageMixin):
    """The Documents tab: per league the team x counting document table (the points each
    document's scoring graph gives) and the card of the Overall graph, which decides how the
    documents count in the Overall ranking."""

    template_name = "ranking/documents.html"
    active_tab = "documents"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        cards = []
        for league in self.filtered(ctx):
            documents = counting_documents(league)
            scores = {d.pk: rubric.scores_for_document(d) for d in documents}
            cards.append(
                {
                    "league": league,
                    "documents": documents,
                    "graph": self.overall_graph_card(league),
                    "rows": [
                        {
                            "team": team,
                            "cells": [scores[d.pk][team.pk] for d in documents],
                            "scored": any(scores[d.pk][team.pk]["reviewed"] for d in documents),
                        }
                        for team in league.teams.order_by("name")
                    ],
                }
            )
        ctx["cards"] = cards
        ctx["ranked"] = [c for c in cards if c["documents"]]
        ctx["unranked"] = [c for c in cards if not c["documents"]]
        return ctx
