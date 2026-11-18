"""The Interviews tab of each sport's Ranking page: per league with an interview, each team's
interview result (``interviews.scoring``) and how many of its interviewers have scored."""

from collections import Counter

from documents.ranking_page import RankingPageMixin
from interviews.models import Interview, InterviewAssignment
from interviews.ranking import HUNDRED
from interviews.scoring import compute_interview_scores, counting_scores_qs


class InterviewsTabMixin(RankingPageMixin):
    template_name = "ranking/interviews.html"
    active_tab = "interviews"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = self.filtered(ctx)
        interviews = {i.league_id: i for i in Interview.objects.filter(league__in=leagues)}
        cards = []
        for league in leagues:
            interview = interviews.get(league.pk)
            if interview is None:
                continue
            expected = Counter(
                InterviewAssignment.objects.filter(interview=interview).values_list(
                    "team_id", flat=True
                )
            )
            scored = Counter(counting_scores_qs(interview).values_list("team_id", flat=True))
            results = compute_interview_scores(interview)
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
                            result["score"] / result["max_points"] * HUNDRED
                            if result["scored"] and result["max_points"]
                            else None
                        ),
                    }
                )
            cards.append({"league": league, "interview": interview, "rows": rows})
        ctx["cards"] = cards
        ctx["without"] = [league for league in leagues if league.pk not in interviews]
        return ctx
