"""What the Ranking pages of the sports share: committee and host only, one league filter saved
per sport, the tab bar, and settings that save as you change them.

``rescue.ranking_page`` and ``soccer.results.ranking_page`` have a sport's own tabs; each handles its
POST actions with ``do_<action>`` methods (``core.web.post_actions``). Nothing here is public, and
an archived tournament is read-only.
"""

from django.contrib import messages
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.functional import cached_property
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin
from core.models import League
from core.roles import Cap
from core.scopes import leagues_for
from core.sports import RANKING_LIST
from core.web.picklists import league_filter_groups
from core.web.post_actions import PostActions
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


def _summary_line(rows) -> str:
    """``Main competition 80%, documents 20% (to the maximum, shared by 3), interviews 0%``: each
    stage or gameplay part by its weight, documents and interviews together when they weigh the
    same."""
    pieces, grouped = [], {}
    for row in rows:
        if group := GROUPS.get(row.kind):
            grouped.setdefault(group, []).append(row)
        elif row.kind:  # not a part the league no longer has
            pieces.append(_piece(row.label, row))
    for group, members in grouped.items():
        if len({(row.weight, row.normalize) for row in members}) == 1:
            pieces.append(_piece(group, members[0], len(members)))
        else:
            pieces += [_piece(row.label, row) for row in members]
    return ", ".join(pieces) or "No part counts yet"


def _piece(name, row, count=1) -> str:
    if not row.weight:
        return f"{name} ({row.status})"
    notes = [row.normalize] if row.normalize else []
    if count > 1:
        notes.append(f"shared by {count}")
    return f"{name} {row.weight}" + (f" ({', '.join(notes)})" if notes else "")


#: The tab a sport has of its own, between the shared ones: ``(key, label)``.
RESULTS_TAB = {
    League.Type.SOCCER: ("matches", "Matches"),
    League.Type.RESCUE: ("runs", "Runs"),
}


class RankingPage(TournamentLockedPostMixin, CapabilityRequiredMixin, PostActions, TemplateView):
    """One tab of a sport's Ranking page. ``sport`` (a ``League.Type`` value) is the sport's class
    attribute, or given in the URLconf for the tabs every sport shares. The route of tab ``key`` is
    ``<sport>:ranking_<key>``."""

    required_caps = Cap.LEAGUE_CONFIGURE
    sport = ""
    active_tab = "overall"

    @property
    def capability_sport(self):
        return self.sport

    def tabs(self) -> list[tuple[str, str, str]]:
        """``(key, label, url name)`` of the sport's tabs."""
        keys = (
            ("overall", "Overall"),
            RESULTS_TAB[self.sport],
            ("documents", "Documents"),
            ("interviews", "Interviews"),
            ("graph", "Scoring graph"),
        )
        return [(key, label, f"{self.sport}:ranking_{key}") for key, label in keys]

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
        ctx["tabs"] = tab_items(
            self.request, self.tabs(), self.active_tab, slug=self.tournament.slug
        )
        ctx["tournament"] = self.tournament
        ctx["sport"] = self.sport
        return ctx

    # -- saving ------------------------------------------------------------------------------

    def action_args(self, request):
        """The posted league, when the caller configures it."""
        league = next((lg for lg in self.leagues if str(lg.pk) == request.POST.get("league")), None)
        if league is None:
            raise Http404
        return (league,)

    @property
    def _autosaving(self) -> bool:
        """Whether the page's script posted: it reads the answer, a plain form gets a page."""
        return "application/json" in self.request.headers.get("Accept", "")

    def saved(self, text, tokens=None):
        """The answer to a save. ``tokens``: the hidden fields the next autosave submits."""
        if self._autosaving:
            return JsonResponse({"message": text, "tokens": tokens or {}})
        messages.success(self.request, text)
        return redirect(self.request.get_full_path())

    def refused(self, error):
        """The answer to a post that saved nothing."""
        if self._autosaving:
            return JsonResponse({"error": error}, status=400)
        messages.error(self.request, f"{error} Nothing was saved.")
        return redirect(self.request.get_full_path())

    def stale(self, error, settings=None, form=None):
        """The 409 when somebody else changed what was posted; the page keeps the draft: the
        ``form`` and the ``settings`` (label -> text)."""
        if self._autosaving:
            return JsonResponse({"error": error, "stale": True}, status=409)
        draft = {"form": form} if form else {"error": error}
        context = {**draft, "settings": settings}
        return render(self.request, "crud/conflict.html", context, status=409)

    def graph_tab_url(self, league=None) -> str:
        """The Scoring graph tab of this sport's Ranking page: the list, or ``league``'s editor."""
        name = f"{self.sport}:ranking_graph"
        slug = self.tournament.slug
        if league is None:
            return reverse(name, kwargs={"slug": slug})
        return reverse(f"{name}_edit", kwargs={"slug": slug, "league": league.pk})

    def overall_summary(self, league, evaluated: overall.Evaluated) -> dict:
        """What ``ranking/_overall_summary.html`` shows of how the league's overall score is made:
        a one-line summary, then the parts with their status, weight and normalization, the problems
        of the graph and the link to the Scoring graph tab."""
        rows = overall.part_rows(evaluated.graph, evaluated.parts)
        found = overall.part_problems(evaluated.graph, evaluated.parts)
        return {
            "league": league,
            "summary": _summary_line(rows),
            "rows": rows,
            "problems": [p.message for p in found],
            "score_error": evaluated.error,
            "graph_url": self.graph_tab_url(league),
        }


class DocumentsRankingView(RankingPage):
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
