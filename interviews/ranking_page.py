"""The Interviews tab of each sport's Ranking page: per interview, each team's
interview result (its scoring graph) and how many of its interviewers have scored."""

from collections import Counter
from decimal import Decimal

from documents.graphs import overall
from documents.graphs.rubric import scores_for_interview
from documents.ranking_page import RankingPageMixin
from documents.scoring import document_max_points
from interviews.models import Interview, InterviewAssignment
from interviews.status import counting_scores_qs


class InterviewsTabMixin(RankingPageMixin):
    template_name = "ranking/interviews.html"
    active_tab = "interviews"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = self.filtered(ctx)
        cards = []
        for league in leagues:
            interviews = list(
                Interview.objects.filter(league=league)
                .order_by("pk")
                .prefetch_related("review_blocks__questions")
            )
            evaluation = overall.evaluate(league) if interviews else None
            cards += [self.card(league, interview, evaluation) for interview in interviews]
        ctx["cards"] = cards
        ctx["without"] = [lg for lg in leagues if not any(c["league"] == lg for c in cards)]
        return ctx

    @staticmethod
    def card(league, interview, evaluation) -> dict:
        expected = Counter(
            InterviewAssignment.objects.filter(interview=interview).values_list(
                "team_id", flat=True
            )
        )
        scored = Counter(counting_scores_qs(interview).values_list("team_id", flat=True))
        results = scores_for_interview(interview, evaluation)
        rows = []
        for team in league.teams.order_by("name"):
            result = results[team.pk]
            rows.append(
                {
                    "team": team,
                    "scored": scored[team.pk],
                    "expected": expected[team.pk],
                    "score": result["score"] if result["scored"] else None,
                    "max_points": result["max_points"],
                    "value": (
                        result["score"] / result["max_points"] * Decimal(100)
                        if result["scored"] and result["max_points"]
                        else None
                    ),
                }
            )
        no_rubric = not document_max_points(interview)
        return {"league": league, "interview": interview, "rows": rows, "no_rubric": no_rubric}
