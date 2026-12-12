"""The Soccer Ranking page: Overall, Matches, Documents and Interviews, per league.

Committee and host only (``league.configure``). Overall is the award total in points (gameplay
Table 1 points + documents + the interview, sportsmanship and community scores, which are entered
here; the interview is computed from the league's interview, and a score entered here overrides
it); Matches is the gameplay place and its Table 1 points, with the Table 1 settings; Documents
and Interviews are the shared tabs (``documents.ranking_page``, ``interviews.ranking_page``). One
ranking: ``soccer.results.award_ranking``.
"""

from contextlib import nullcontext
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.views.generic import TemplateView

from core.activity.audit import audit_context
from core.archive import lock_tournament
from core.models import League
from core.roles import Sport
from documents.conflicts import conflict_reasons
from documents.ranking import POINTS_LIMIT, parse_amount, settings_of
from documents.ranking_page import DocumentsTabMixin, RankingPageMixin
from interviews.ranking_page import InterviewsTabMixin
from soccer.models import AwardScore
from soccer.results.award_ranking import DEFAULT_MAXIMA, award_ranking, maxima_for, scoring_for

TABS = (
    ("overall", "Overall", "soccer:ranking_overall"),
    ("matches", "Matches", "soccer:ranking_matches"),
    ("documents", "Documents", "soccer:ranking_documents"),
    ("interviews", "Interviews", "soccer:ranking_interviews"),
)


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
        raise ValueError(f"\u201c{raw.strip()}\u201d is not a number.") from None
    if not value.is_finite():
        raise ValueError(f"\u201c{raw.strip()}\u201d is not a number.")
    if value < 0 or (maximum is not None and value > maximum):
        raise ValueError(
            f"{value:g} is outside 0 to {maximum:g}."
            if maximum is not None
            else f"{value:g} is below 0."
        )
    return value.quantize(Decimal("0.01"))


class _SoccerRanking(RankingPageMixin, TemplateView):
    sport = League.Type.SOCCER
    capability_sport = Sport.SOCCER
    tabs = TABS


def _plain(value) -> str:
    """A saved score as typed: ``2.5``, ``3``, empty for none."""
    return "" if value is None else format(Decimal(value).normalize(), "f")


class OverallView(_SoccerRanking):
    template_name = "soccer/ranking_page/overall.html"
    active_tab = "overall"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        cards = []
        for league in self.filtered(ctx):
            ranking = award_ranking(league)
            conflicts = conflict_reasons(
                self.request.user, league, [row.team for row in ranking.rows]
            )
            rows = [
                {
                    "row": row,
                    "conflict": conflicts.get(row.team.pk),
                    "blocked": row.team.pk in conflicts and not self.staff.everything,
                    "cells": [
                        {
                            "key": key,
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
            maxima = [(c.value, c.label, ranking.maxima[c.value]) for c in AwardScore.Criterion]
            cards.append(
                {
                    "league": league,
                    "ranking": ranking,
                    "rows": rows,
                    "maxima": maxima,
                    "token": self.ranking_token("save_maxima", league),
                }
            )
        ctx["cards"] = cards
        return ctx

    def act(self, request, action, league):
        if league is None:
            raise Http404
        if action == "save_maxima":
            return self.save_maxima(request, league), "Saved"
        if action == "save_scores":
            return self.save_scores(request, league)
        return super().act(request, action, league)

    @staticmethod
    def save_maxima(request, league) -> str | None:
        """The highest score of the documents and of each hand-entered criterion."""
        stored = {}
        for part in DEFAULT_MAXIMA:
            raw = request.POST.get(f"max_{part}")
            if raw is None:
                continue
            value = parse_amount(raw, high=POINTS_LIMIT)
            if value is None or value <= 0:
                return f"The maxima must be numbers above 0 and up to {POINTS_LIMIT:g}."
            stored[part] = str(value)
        settings = settings_of(league)
        settings.overall = {**settings.overall, **stored}
        settings.save()
        return None

    def save_scores(self, request, league):
        """The hand-entered scores: the form posts every cell, only the changed ones are written,
        and a cell somebody else changed meanwhile is reported and kept. A reviewer cannot score a
        team they have a conflict of interest with; a host is not bound by it, but the audit entry
        notes it."""
        maxima = maxima_for(league)
        teams = {team.pk: team for team in league.teams.all()}
        conflicts = conflict_reasons(request.user, league, list(teams.values()))
        blocked = not self.staff.everything
        errors, changes = {}, []
        for team_id, team in teams.items():
            if team_id in conflicts and blocked:
                continue
            for criterion in AwardScore.Criterion.values:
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
            return "Nothing was saved: " + " ".join(errors.values()), ""

        saved, stale = 0, []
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
                if (None if now is None else Decimal(now)) != orig:
                    stale.append(f"{team.name} ({AwardScore.Criterion(criterion).label})")
                    continue
                reasons = conflicts.get(team.pk)
                note = {"conflict": "; ".join(reasons)} if reasons else None
                with audit_context(additional_data=note) if note else nullcontext():
                    saved += self._write(row, team, criterion, value)
        if stale:
            messages.warning(
                request,
                "Changed by someone else meanwhile, so not overwritten: "
                + ", ".join(stale)
                + ". Check the values shown now and enter yours again if needed.",
            )
        return None, f"Saved {saved} score{'s' if saved != 1 else ''}."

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
        scoring = scoring_for(self.tournament)
        ctx["scoring"] = scoring
        ctx["scoring_token"] = self.ranking_token("save_table1", None)
        ctx["top_points_text"] = ", ".join(f"{p:g}" for p in scoring["top_points"])
        ctx["cards"] = [
            {"league": league, "ranking": award_ranking(league)} for league in self.filtered(ctx)
        ]
        return ctx

    def act(self, request, action, league):
        if action != "save_table1":
            raise Http404
        current = scoring_for(self.tournament)
        try:
            top = [
                Decimal(p.strip())
                for p in request.POST.get("top_points", "").split(",")
                if p.strip()
            ]
            base = Decimal(request.POST.get("base", current["base"]))
        except InvalidOperation:
            return "Points must be numbers, the first places comma-separated.", ""
        if not base.is_finite() or not all(p.is_finite() for p in top):
            return "Points must be numbers, the first places comma-separated.", ""
        if base < 0 or any(p < 0 for p in top):
            return "Points cannot be negative.", ""
        if base > POINTS_LIMIT or any(p > POINTS_LIMIT for p in top):
            return f"Points cannot be above {POINTS_LIMIT:g}.", ""
        stored = dict(self.tournament.award_scoring or {})
        stored["top_points"] = [float(p) for p in top] or [float(p) for p in current["top_points"]]
        stored["base"] = float(base)
        self.tournament.award_scoring = stored
        self.tournament.save(update_fields=["award_scoring"])
        return None, "Saved"


class DocumentsView(DocumentsTabMixin, _SoccerRanking):
    def documents_max(self, league):
        return maxima_for(league)["documents"]


class InterviewsView(InterviewsTabMixin, _SoccerRanking):
    pass
