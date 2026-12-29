"""Rescue stage ranking views: the standings page and its print version."""

from django.shortcuts import render
from django.template.defaultfilters import floatformat
from django.utils import timezone, translation
from django.views.generic import TemplateView

from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.roles import Cap
from core.standings_pdf.render import Table
from rescue import place_overrides
from rescue.models import RescueRankingConfig
from rescue.publishing import public_overall, round_tables
from rescue.ranking import compute_ranking
from rescue.ranking_overall import compute_overall
from rescue.technical_challenge import compute_technical_challenge_scores
from rescue.views.guards import (
    _is_run_stage,
    _is_technical_challenge_stage,
    _require_rescue_stage,
    _require_run_stage,
)


def _ranking_context(tournament, stage):
    """Shared standings context for the ranking and print views: the internal stage ranking,
    with the places organizers set by hand."""
    rows, mode, best_n = compute_ranking(
        stage, config=getattr(stage, "rescue_ranking_config", None)
    )
    place_overrides.apply(rows, place_overrides.stage_overrides(stage))
    return {
        "tournament": tournament,
        "league": stage.league,
        "stage": stage,
        "rows": rows,
        "mode": mode,
        "mode_label": RescueRankingConfig.Counting(mode).label,
        "best_n": best_n,
    }


class RescueRankingView(CapabilityRequiredMixin, StageScopedMixin, TemplateView):
    """Team standings for a Rescue run stage, internal: the public sees round scores and the
    Overall ranking on the league's standings page once the committee publishes them
    (``rescue.publishing``)."""

    required_caps = Cap.RANKING_VIEW
    template_name = "rescue/ranking.html"

    def get(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        return render(request, self.template_name, _ranking_context(self.tournament, stage))


class RescueRankingPrintView(CapabilityRequiredMixin, StageScopedMixin, TemplateView):
    """Browser printing for anyone who can read :class:`RescueRankingView`."""

    required_caps = Cap.RANKING_VIEW
    template_name = "rescue/ranking_print.html"

    def get(self, request, *args, **kwargs):
        stage = _require_run_stage(_require_rescue_stage(self.stage))
        ctx = _ranking_context(self.tournament, stage)
        ctx["generated_at"] = timezone.now()
        return render(request, self.template_name, ctx)


def _total(total) -> str:
    """A total as the exports show it: two decimals, a dash while the score is undefined."""
    return "—" if total is None else floatformat(total, 2)


def _league_tables(league):
    """All standings uses only published scores and totals, even for an organizer."""
    rows = public_overall(league)
    if rows:
        yield Table(
            f"{league.name} · Overall ranking",
            ["Rank", "Team", "Total"],
            [[str(row.rank or "—"), row.team.name, _total(row.total)] for row in rows],
        )
    for card in round_tables(league):
        units = "Normalized scores" if card.normalized else "Points"
        precision = 2 if card.normalized else -1
        yield Table(
            f"{league.name} · {card.stage.name} · {units}",
            ["Team", *(r.name for r in card.rounds)],
            [
                [team.name, *("—" if s is None else floatformat(s, precision) for s in scores)]
                for team, scores in card.rows
            ],
        )


def _rank(row):
    """A staff table's place, with the computed one next to a place set by hand."""
    place = str(row.rank or "—")
    if row.overridden:
        place += f" (overridden, computed {row.computed_place or '—'})"
    return place


def _internal_overall(league):
    ranking = compute_overall(league)
    place_overrides.apply(ranking.rows, place_overrides.overall_overrides(league))
    return Table(
        f"{league.name} · Overall ranking · Internal",
        [
            "Rank",
            "Team",
            *(p.label for p in ranking.parts),  # the weights live in the league's scoring graph
            "Total",
        ],
        [
            [
                _rank(row),
                row.team.name,
                *(floatformat(row.values[p.key], 2) for p in ranking.parts),
                _total(row.total) + (" (incomplete)" if row.incomplete else ""),
            ]
            for row in ranking.rows
        ],
    )


def pdf_tables(league, stage, caps, *, overall) -> list[Table]:
    """Staff-only rankings are separate exports from All standings. A printed PDF is in English,
    whatever language the page is in."""
    with translation.override("en"):
        return list(_pdf_tables(league, stage, overall=overall))


def _pdf_tables(league, stage, *, overall):
    if overall:
        yield _internal_overall(league)
    elif stage is None:
        yield from _league_tables(league)
    elif _is_technical_challenge_stage(stage):
        scores = compute_technical_challenge_scores(stage)
        yield Table(
            f"{league.name} · {stage.name} · Internal",
            ["Team", "Score"],
            [
                [team.name, floatformat(scores[team.pk]["raw"], 2)]
                for team in league.teams.order_by("name")
            ],
        )
    elif _is_run_stage(stage):
        ctx = _ranking_context(league.tournament, stage)
        yield Table(
            f"{league.name} · {stage.name} · Internal · {ctx['mode_label']}, best {ctx['best_n']}",
            ["Rank", "Team", "Score", "Time", "Games used"],
            [
                [
                    _rank(row),
                    row.team.name,
                    floatformat(row.final_score, 2),
                    f"{row.total_time_seconds}s",
                    ", ".join(
                        floatformat(game.effective_score, 1) for game in row.games if game.used
                    ),
                ]
                for row in ctx["rows"]
            ],
        )
