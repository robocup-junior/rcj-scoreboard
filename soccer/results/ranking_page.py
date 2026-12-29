"""The Soccer Ranking page: Overall, Matches, Documents and Interviews, per league.

Committee and host only (``league.configure``). Overall is the award total in points, from the
league's scoring graph (gameplay Table 1 points + documents + the interview, sportsmanship and
community scores, which are entered here; the interview is computed from the league's interviews,
and a score entered here overrides it), with a short summary of how it is made; Matches is the
gameplay place and its points; Documents and Interviews are the shared tabs
(``documents.ranking_page``, ``interviews.ranking_page``) and show plain results. The graph is
edited on the Scoring graph tab. One ranking: ``soccer.results.award_ranking``.
"""

from contextlib import nullcontext
from decimal import Decimal, InvalidOperation

from django.db import transaction
from django.http import Http404
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext, override
from django.views.generic import TemplateView

from core.activity.audit import audit_context
from core.archive import lock_tournament
from core.concurrency import token_matches
from core.models import League
from core.roles import Sport
from documents.conflicts import conflict_reasons
from documents.graphs import overall
from documents.graphs.tab import ScoringGraphEditMixin, ScoringGraphListMixin
from documents.ranking_page import DocumentsTabMixin, RankingPageMixin
from interviews.ranking_page import InterviewsTabMixin
from soccer.models import AwardScore
from soccer.results.award_ranking import award_ranking, maxima_of, override_token

TABS = (
    ("overall", gettext_lazy("Overall"), "soccer:ranking_overall"),
    ("matches", gettext_lazy("Matches"), "soccer:ranking_matches"),
    ("documents", gettext_lazy("Documents"), "soccer:ranking_documents"),
    ("interviews", gettext_lazy("Interviews"), "soccer:ranking_interviews"),
    ("graph", gettext_lazy("Scoring graph"), "soccer:ranking_graph"),
)

#: The hand-entered scores by their short names, for the cells of the Overall table.
CELL_LABELS = {
    AwardScore.Criterion.INTERVIEW: gettext_lazy("Interview"),
    AwardScore.Criterion.SPORTSMANSHIP: gettext_lazy("Sportsmanship"),
    AwardScore.Criterion.COMMUNITY: gettext_lazy("Community"),
}


def parse_points(raw: str, maximum: Decimal | None) -> Decimal | None:
    """A typed score: blank is "no score" (``None``); otherwise a number from 0 to ``maximum`` (no
    upper bound for ``None``: the value shown before, which may predate a lowered maximum).
    ``ValueError`` carries the message for the person entering it."""
    text = raw.strip().replace(",", ".")
    if not text:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        value = None
    if value is None or not value.is_finite():
        raise ValueError(_("“%(value)s” is not a number.") % {"value": raw.strip()})
    if value < 0 or (maximum is not None and value > maximum):
        raise ValueError(
            _("%(value)s is outside 0 to %(max)s.") % {"value": f"{value:g}", "max": f"{maximum:g}"}
            if maximum is not None
            else _("%(value)s is below 0.") % {"value": f"{value:g}"}
        )
    return value.quantize(Decimal("0.01"))


class _SoccerRanking(RankingPageMixin, TemplateView):
    sport = League.Type.SOCCER
    capability_sport = Sport.SOCCER
    tabs = TABS


def _plain(value) -> str:
    """A saved score as typed: ``2.5``, ``3``, empty for none."""
    return "" if value is None else format(Decimal(value).normalize(), "f")


class GraphView(ScoringGraphListMixin, _SoccerRanking):
    """The Scoring graph tab: the leagues and where their graphs come from."""


class GraphEditView(ScoringGraphEditMixin, _SoccerRanking):
    """The editor of one league's scoring graph."""


class OverallView(_SoccerRanking):
    template_name = "soccer/ranking_page/overall.html"
    active_tab = "overall"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        cards = []
        for league in self.filtered(ctx):
            evaluation = overall.evaluate(league)
            ranking = award_ranking(league, evaluation)
            conflicts = conflict_reasons(
                self.request.user, league, [row.team for row in ranking.rows]
            )
            rows = [
                {
                    "row": row,
                    "override_token": override_token(row.team, league.tournament, "overrides"),
                    "conflict": conflicts.get(row.team.pk),
                    "blocked": row.team.pk in conflicts and not self.staff.everything,
                    "cells": [
                        {
                            "key": key,
                            "label": CELL_LABELS[key],
                            "name": f"score_{row.team.pk}_{key}",
                            "maximum": ranking.maxima[key],
                            "saved": _plain(row.hand_saved.get(key)),
                            "computed": key == AwardScore.Criterion.INTERVIEW
                            and ranking.interview_computed,
                            "computed_value": row.computed_interview,
                        }
                        for key in ranking.criteria
                    ],
                }
                for row in ranking.rows
            ]
            maxima = [
                (c.value, c.label, ranking.maxima[c.value])
                for c in AwardScore.Criterion
                if c.value in ranking.maxima
            ]
            cards.append(
                {
                    "league": league,
                    "ranking": ranking,
                    "rows": rows,
                    "maxima": maxima,
                    "summary": self.overall_summary(league, evaluation),
                }
            )
        ctx["cards"] = cards
        return ctx

    def act(self, request, action, league):
        if league is None:
            raise Http404
        if action == "save_scores":
            return self.save_scores(request, league)
        return super().act(request, action, league)

    def save_scores(self, request, league):
        """The hand-entered scores: the form posts every cell, only the changed ones are written,
        and a cell somebody else changed meanwhile is reported and kept. A reviewer cannot score a
        team they have a conflict of interest with; a host is not bound by it, but the audit entry
        notes it."""
        maxima = maxima_of(overall.graph_of(league))
        teams = {team.pk: team for team in league.teams.all()}
        conflicts = conflict_reasons(request.user, league, list(teams.values()))
        blocked = not self.staff.everything
        if conflicts and not blocked:
            with override("en"):  # noted in the activity log, which is in English
                conflicts = conflict_reasons(request.user, league, list(teams.values()))
        errors, changes = {}, []
        for team_id, team in teams.items():
            if team_id in conflicts and blocked:
                continue
            for criterion in maxima:
                name = f"score_{team_id}_{criterion}"
                if name not in request.POST:
                    continue
                try:
                    orig = parse_points(request.POST.get(f"orig_{team_id}_{criterion}", ""), None)
                    value = parse_points(request.POST[name], None)
                    if value != orig:  # an unchanged cell may predate a lowered maximum
                        value = parse_points(request.POST[name], maxima[criterion])
                except ValueError as exc:
                    errors[name] = str(exc)
                    continue
                if value != orig:
                    changes.append((team, criterion, orig, value))
        if errors:
            return _("Nothing was saved: %(reasons)s") % {"reasons": " ".join(errors.values())}, ""

        saved = 0
        self.stale_scores = {}
        self.saved_tokens = {}
        with transaction.atomic():
            # Tournament row first (and the archive re-checked on it), then the score rows.
            lock_tournament(self.tournament.pk)
            existing = {
                (row.team_id, row.criterion): row
                for row in AwardScore.objects.select_for_update()
                .filter(team__league=league)
                .order_by("pk")
            }
            for team, criterion, orig, value in changes:
                row = existing.get((team.pk, criterion))
                now = None if row is None else row.points
                if not token_matches(_plain(now), _plain(orig)):
                    label = f"{team.name} ({AwardScore.Criterion(criterion).label})"
                    self.stale_scores[label] = (
                        _plain(value) if value is not None else _("Clear score")
                    )
                    continue
                reasons = conflicts.get(team.pk)
                note = {"conflict": "; ".join(reasons)} if reasons else None
                with audit_context(additional_data=note) if note else nullcontext():
                    saved += self._write(row, team, criterion, value)
                self.saved_tokens[f"orig_{team.pk}_{criterion}"] = _plain(value)
        if self.stale_scores:
            error = _("Someone else changed these scores: %(scores)s.") % {
                "scores": ", ".join(self.stale_scores)
            }
            if saved:
                error += f" {_('Your other changes were saved.')}"
            return error, ""
        return None, ngettext("Saved %(n)s score.", "Saved %(n)s scores.", saved) % {"n": saved}

    @staticmethod
    def _write(row, team, criterion, value) -> int:
        """Apply one changed cell (a blank deletes the score); the number of rows written."""
        if value is None:
            if row is None:
                return 0
            row.delete()
        elif row is None:
            AwardScore.objects.create(team=team, criterion=criterion, points=value)
        else:
            row.points = value
            row.save(update_fields=["points"])
        return 1


class MatchesView(_SoccerRanking):
    template_name = "soccer/ranking_page/matches.html"
    active_tab = "matches"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["cards"] = []
        for league in self.filtered(ctx):
            ranking = award_ranking(league)
            for row in ranking.rows:
                row.gameplay_token = override_token(
                    row.team, league.tournament, "gameplay_overrides"
                )
            ctx["cards"].append({"league": league, "ranking": ranking})
        return ctx


class DocumentsView(DocumentsTabMixin, _SoccerRanking):
    pass


class InterviewsView(InterviewsTabMixin, _SoccerRanking):
    pass
