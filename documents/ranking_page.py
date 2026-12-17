"""What the Ranking pages of the sports share: committee and host only, one league filter saved
per sport, the tab bar, and settings that save as you change them.

A sport's page (``rescue.ranking_page``, ``soccer.results.ranking_page``) sets ``sport``, ``tabs`` and
``active_tab`` and handles its own POST actions through ``act``. Nothing here is public, and an
archived tournament is read-only (``core.archive.locks_tournament``).
"""

from django.contrib import messages
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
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
from documents.scoring import counting_documents

#: How the documents and the interviews are named in the one-line summary of the overall score.
GROUPS = {"document": "documents", "interview": "interviews"}


def _base_weight(text: str) -> str:
    """``"20%"`` of ``"20% shared by 3 parts"``."""
    return text.split(" shared by ")[0]


def _summary_line(parts, rows) -> str:
    """``Main competition 80%, documents 20% (to the maximum, shared by 3), interviews 0%``: each
    stage or gameplay part by its weight, documents and interviews together when they weigh the
    same."""
    pieces, grouped = [], {}
    for part, row in zip(parts, rows, strict=False):
        group = GROUPS.get(part.kind)
        if group:
            grouped.setdefault(group, []).append(row)
        else:
            pieces.append(_piece(row["label"], row, 1))
    for group, members in grouped.items():
        same = len({(_base_weight(r["weight"]), r["normalize"]) for r in members}) == 1
        if same:
            pieces.append(_piece(group, members[0], len(members)))
        else:
            pieces += [_piece(r["label"], r, 1) for r in members]
    return ", ".join(pieces) or "No part counts yet"


def _piece(name, row, count) -> str:
    if not row["weight"]:
        return f"{name} ({row['status']})"
    notes = [row["normalize"]] if row["normalize"] else []
    if count > 1:
        notes.append(f"shared by {count}")
    return f"{name} {_base_weight(row['weight'])}" + (f" ({', '.join(notes)})" if notes else "")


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

    def graph_tab_url(self, league=None) -> str:
        """The Scoring graph tab of this sport's Ranking page: the list, or ``league``'s editor
        (the route of the editor is the tab's with ``_edit``)."""
        name = next(name for key, _label, name in self.tabs if key == "graph")
        slug = self.tournament.slug
        if league is None:
            return reverse(name, kwargs={"slug": slug})
        return reverse(f"{name}_edit", kwargs={"slug": slug, "league": league.pk})

    def overall_summary(self, league, score_error: str) -> dict:
        """What ``ranking/_overall_summary.html`` shows of how the league's overall score is made:
        a one-line summary, then the parts with their status, weight and normalization, the problems
        of the graph and the link to the Scoring graph tab."""
        parts = overall.parts_of(league)
        graph = overall.graph_of(league, parts)
        weights = overall.part_weights(graph, parts)
        status = overall.part_status(league, graph, parts)  # the parts in order, then removed ones
        rows = [
            {"label": label, "status": text, **vars(weights[parts[i].key])}
            if i < len(parts)
            else {"label": label, "status": text, "weight": "", "normalize": ""}
            for i, (label, text, _node) in enumerate(status)
        ]
        return {
            "league": league,
            "summary": _summary_line(parts, rows),
            "rows": rows,
            "problems": [p.message for p in overall.part_problems(graph, parts)],
            "score_error": score_error,
            "graph_url": self.graph_tab_url(league),
        }

    @locks_tournament
    def post(self, request, *args, **kwargs):
        action = request.POST.get("action") or ""
        league = self.league_of(request) if request.POST.get("league") else None
        error, text = self.act(request, action, league)
        wants_json = "application/json" in request.headers.get("Accept", "")
        form = getattr(self, "stale_form", None)
        scores = getattr(self, "stale_scores", None)
        if form or scores:
            if wants_json:
                return JsonResponse({"error": error, "stale": True}, status=409)
            context = (
                {"form": form, "settings": scores} if form else {"error": error, "settings": scores}
            )
            return render(request, "crud/conflict.html", context, status=409)
        if wants_json:
            if error:
                return JsonResponse({"error": error}, status=400)
            # Each key is the name of the hidden field the next autosave will submit.
            return JsonResponse(
                {"message": text or "Saved", "tokens": getattr(self, "saved_tokens", {})}
            )
        if error:
            messages.error(request, f"{error} Nothing was saved.")
        else:
            messages.success(request, text or "Saved.")
        return redirect(request.get_full_path())


class DocumentsTabMixin(RankingPageMixin):
    """The Documents tab: per league the team x counting document table, with the points each
    document's score gives."""

    template_name = "ranking/documents.html"
    active_tab = "documents"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        cards = []
        for league in self.filtered(ctx):
            documents = counting_documents(league)
            evaluation = overall.evaluate(league) if documents else None
            scores = {d.pk: rubric.scores_for_document(d, evaluation) for d in documents}
            cards.append(
                {
                    "league": league,
                    "documents": documents,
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
