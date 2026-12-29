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
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, pgettext

from core.archive import locks_tournament
from core.roles import Cap
from core.sports import RANKING_LIST
from core.web.sport_tabs import SportTabMixin, resolve_league_filter
from documents.graphs import overall, rubric
from documents.scoring import counting_documents

#: How the documents and the interviews are named in the one-line summary of the overall score.
GROUPS = {"document": gettext_lazy("documents"), "interview": gettext_lazy("interviews")}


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
        same = len({(r["base"], r["normalize"]) for r in members}) == 1
        if same:
            pieces.append(_piece(group, members[0], len(members)))
        else:
            pieces += [_piece(r["label"], r, 1) for r in members]
    return ", ".join(pieces) or _("No part counts yet")


def _piece(name, row, count) -> str:
    if not row["weight"]:
        status = row["status"]  # its texts are marked in ranking/_overall_summary.html
        return f"{name} ({pgettext('part of a score', status)})"
    notes = [row["normalize"]] if row["normalize"] else []
    if count > 1:
        notes.append(_("shared by %(count)s") % {"count": count})
    return f"{name} {row['base']}" + (f" ({', '.join(notes)})" if notes else "")


class RankingPageMixin(SportTabMixin):
    required_caps = Cap.LEAGUE_CONFIGURE
    #: ``League.Type`` value of the sport; the page sets ``capability_sport`` to the same.
    sport = ""
    #: ``(key, label, url name)`` of the sport's tabs.
    tabs = ()
    active_tab = "overall"
    keep_sport = False

    @cached_property
    def leagues(self) -> list:
        """The sport's leagues the caller configures, in league order."""
        return self.scoped_leagues()

    def filtered(self, ctx) -> list:
        """The leagues the saved filter keeps; adds the filter bar to ``ctx``."""
        lf = resolve_league_filter(
            self.request,
            self.tournament,
            list_key=RANKING_LIST,
            leagues=self.leagues,
            sport=self.sport,
            carry=(),
        )
        ctx.update(lf.context())
        return lf.leagues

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

    def overall_summary(self, league, evaluation) -> dict:
        """What ``ranking/_overall_summary.html`` shows of how the league's overall score is made:
        a one-line summary, then the parts with their status, weight and normalization, the problems
        of the graph and the link to the Scoring graph tab. ``evaluation`` is the
        ``overall.evaluate`` of the league that its ranking was made from."""
        parts, graph = evaluation.parts, evaluation.graph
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
            "score_error": evaluation.error,
            "graph_url": self.graph_tab_url(league),
        }

    @locks_tournament
    def post(self, request, *args, **kwargs):
        action = request.POST.get("action") or ""
        league = self.league_of(request) if request.POST.get("league") else None
        error, text = self.act(request, action, league)
        wants_json = "application/json" in request.headers.get("Accept", "")  # not translated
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
                {"message": text or _("Saved"), "tokens": getattr(self, "saved_tokens", {})}
            )
        if error:
            messages.error(request, _("%(problem)s Nothing was saved.") % {"problem": error})
        else:
            messages.success(request, text or _("Saved."))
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
