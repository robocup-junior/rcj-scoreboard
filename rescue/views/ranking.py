"""Rescue stage ranking views: the standings page, its print version and the PDF tables."""

from django.shortcuts import render
from django.template.defaultfilters import floatformat
from django.utils import timezone
from django.views.generic import View

from core.mixins import CapabilityRequiredMixin
from core.roles import Cap
from core.standings_pdf.render import Table
from rescue.constants import RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE
from rescue.models import RUN_STAGE_TYPES
from rescue.place_overrides import staff_overall, staff_ranking
from rescue.publishing import public_overall, round_tables
from rescue.ranking_stages import technical_challenge_scores
from rescue.views.base import RescueStagePage


class RescueRankingView(CapabilityRequiredMixin, RescueStagePage, View):
    """Team standings for a Rescue run stage, internal: the public sees round scores and the
    Overall ranking on the league's standings page once the committee publishes them
    (``rescue.publishing``)."""

    required_caps = Cap.RANKING_VIEW
    stage_types = RUN_STAGE_TYPES
    template_name = "rescue/ranking.html"

    def get(self, request, *args, **kwargs):
        ranking = staff_ranking(self.stage)
        context = self.page_context(
            rows=ranking.rows,
            mode_label=ranking.config.get_count_mode_display(),
            best_n=ranking.config.best_n,
            generated_at=timezone.now(),
        )
        return render(request, self.template_name, context)


class RescueRankingPrintView(RescueRankingView):
    """Browser printing."""

    template_name = "rescue/ranking_print.html"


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
    ranking = staff_overall(league)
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


def pdf_tables(league, stage, caps, *, overall):
    """Staff-only rankings are separate exports from All standings."""
    if overall:
        yield _internal_overall(league)
    elif stage is None:
        yield from _league_tables(league)
    elif stage.stage_type == RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE:
        scores = technical_challenge_scores(stage)
        yield Table(
            f"{league.name} · {stage.name} · Internal",
            ["Team", "Score"],
            [
                [team.name, floatformat(scores[team.pk], 2) if team.pk in scores else "—"]
                for team in league.teams.order_by("name")
            ],
        )
    elif stage.stage_type in RUN_STAGE_TYPES:
        ranking = staff_ranking(stage)
        counted = f"{ranking.config.get_count_mode_display()}, best {ranking.config.best_n}"
        yield Table(
            f"{league.name} · {stage.name} · Internal · {counted}",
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
                for row in ranking.rows
            ],
        )
