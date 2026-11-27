"""The organizer team page: every interviewer's scores and comments for one team, with
"Reopen" for a submitted score and "Clear conflict" for a declared one. Comments are shown to
organizers only."""

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.ids import parse_pk
from core.models import Team, User
from documents.scoring import question_top
from interviews.hub import InterviewsScopeMixin
from interviews.models import InterviewAssignment, InterviewScore
from interviews.scoring import compute_interview_scores
from interviews.status import PILLS, STATES, blocks_of, state_of, total_of


class _TeamScope(InterviewsScopeMixin):
    def team_and_interview(self):
        interview = self.interview(self.kwargs["pk"])
        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=interview.league)
        return interview, team

    def team_url(self, interview, team):
        return self.url("interviews:team", pk=interview.pk, team_pk=team.pk)


class TeamView(_TeamScope, TemplateView):
    template_name = "interviews/team.html"
    http_method_names = ["get", "head", "options"]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        interview, team = self.team_and_interview()
        blocks = blocks_of(interview)
        scores = {
            s.interviewer_id: s
            for s in InterviewScore.objects.filter(interview=interview, team=team)
        }
        assigned = set(
            InterviewAssignment.objects.filter(interview=interview, team=team).values_list(
                "interviewer_id", flat=True
            )
        )
        users = User.objects.filter(pk__in=assigned | set(scores)).order_by(
            "first_name", "last_name", "email"
        )
        entries = []
        for user in users:
            score = scores.get(user.pk)
            state = state_of(score)
            values = score.scores if score else {}
            comments = score.comments if score else {}
            entries.append(
                {
                    "interviewer": user,
                    "score": score,
                    "assigned": user.pk in assigned,
                    "state": state,
                    "label": STATES[state],
                    "pill": PILLS[state],
                    "total": total_of(score, blocks),
                    "blocks": [
                        {
                            "block": block,
                            "questions": [
                                (q, values.get(str(q.pk)), question_top(q))
                                for q in block.questions.all()
                            ],
                            "comment": comments.get(str(block.pk), ""),
                        }
                        for block in blocks
                    ],
                    "overall": comments.get("overall", ""),
                }
            )
        ctx.update(
            interview=interview,
            team=team,
            entries=entries,
            result=compute_interview_scores(interview)[team.pk],
            status_url=self.url("interviews:status"),
            reopen_url=self.url("interviews:score_reopen", pk=interview.pk, team_pk=team.pk),
            clear_url=self.url("interviews:conflict_clear", pk=interview.pk, team_pk=team.pk),
        )
        return ctx


class _ScoreAction(TournamentLockedPostMixin, _TeamScope, View):
    """A POST on one interviewer's score of the team (``interviewer``: a user pk)."""

    def score(self, interview, team, **lookup):
        return get_object_or_404(
            InterviewScore.objects.select_related("interviewer"),
            interview=interview,
            team=team,
            interviewer_id=parse_pk(self.request.POST.get("interviewer", "")) or 0,
            **lookup,
        )


class ScoreReopenView(_ScoreAction):
    """Make a submitted score a draft again: the interviewer can change and submit it."""

    def locked_post(self, request, *args, **kwargs):
        interview, team = self.team_and_interview()
        score = self.score(interview, team, submitted_at__isnull=False)
        score.submitted_at = None
        score.reopened_at = timezone.now()
        score.reopen_requested_at = None
        score.save(
            update_fields=["submitted_at", "reopened_at", "reopen_requested_at", "updated_at"]
        )
        name = score.interviewer.get_full_name() or score.interviewer.email
        messages.success(
            request,
            f"Reopened {name}'s score of {team.name}: it no longer counts until they "
            "submit it again.",
        )
        return redirect(self.team_url(interview, team))


class ConflictClearView(_ScoreAction):
    """Clear a declared conflict of interest: the interviewer can score the team again."""

    def locked_post(self, request, *args, **kwargs):
        interview, team = self.team_and_interview()
        score = self.score(interview, team, conflict_declared_at__isnull=False)
        score.conflict_declared_at = None
        score.conflict_reason = ""
        score.save(update_fields=["conflict_declared_at", "conflict_reason", "updated_at"])
        name = score.interviewer.get_full_name() or score.interviewer.email
        messages.success(request, f"Cleared {name}'s conflict with {team.name}.")
        return redirect(self.team_url(interview, team))
