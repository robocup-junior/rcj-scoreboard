"""The interviewer's pages: "My interviews", and the score form of one assigned team with its
writes (``documents.sheet_views``). Only the interviewer the team is assigned to opens and writes
their own score."""

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.functional import cached_property
from django.views.generic import TemplateView

from core.mixins import RoleRequiredMixin, TournamentScopedMixin
from core.models import Team
from core.people.managers import managers
from core.roles import Cap
from core.web.shell import own_work_sports
from documents.conflicts import conflict_reasons
from documents.scoring import rubric_blocks
from documents.sheet_views import (
    CONFLICT_DECLARED_MESSAGE,
    SheetAskReopenView,
    SheetConflictView,
    SheetFormView,
    SheetMixin,
    SheetSaveView,
    SheetSubmitView,
)
from interviews.interviewer import interview_cards, interview_sports, rows_for, score_url
from interviews.models import Interview, InterviewAssignment, InterviewScore


class MyInterviewsView(TournamentScopedMixin, TemplateView):
    """A card per interview with teams assigned to the signed-in user, one row per team with
    their own progress. Open to whoever the sidebar or the Interviews hub links it for: an
    interviewer, or an organizer with a team assigned; a 404 for anyone else (as My reviews)."""

    template_name = "interviews/my_interviews.html"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            self.ensure_visible()
            return redirect_to_login(request.get_full_path())
        if not (
            own_work_sports(self.staff, Cap.INTERVIEW_SCORE, Cap.INTERVIEWS_CONFIGURE)
            or InterviewAssignment.objects.filter(
                interviewer=request.user, interview__league__tournament=self.tournament
            ).exists()
        ):
            raise Http404("You are not an interviewer in this tournament.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["cards"] = interview_cards(
            self.request.user, self.tournament, interview_sports(self.staff)
        )
        return ctx


class _ScoreMixin(RoleRequiredMixin, SheetMixin):
    """The caller's score of one team of one interview, for interviewers of its sport (404 for
    anyone else, as on the organizer pages, and for an interview or team not in this tournament;
    403 when not assigned)."""

    required_role = "interviewers"
    sheet_model = InterviewScore
    noun = "score"

    @cached_property
    def interview(self):
        return get_object_or_404(
            Interview.objects.select_related("league", "league__tournament"),
            pk=self.kwargs["pk"],
            league__tournament=self.tournament,
        )

    @cached_property
    def team(self):
        return get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.interview.league)

    def has_required_role(self) -> bool:
        if Cap.INTERVIEW_SCORE not in self.staff.caps(self.interview.league):
            raise Http404("This interview is not for your sport.")
        return True

    def check_assigned(self, *, declared_ok=False) -> None:
        """Also refuses a conflict of interest that no organizer confirmed."""
        assignment = InterviewAssignment.objects.filter(**self.sheet_key()).first()
        if assignment is None:
            raise PermissionDenied("You are not assigned to interview this team.")
        if (
            not declared_ok
            and InterviewScore.objects.filter(
                **self.sheet_key(), conflict_declared_at__isnull=False
            ).exists()
        ):
            raise PermissionDenied(CONFLICT_DECLARED_MESSAGE)
        reasons = conflict_reasons(self.request.user, self.interview.league, [self.team]).get(
            self.team.pk
        )
        if reasons and not assignment.conflict_confirmed:
            raise PermissionDenied(
                "You have a conflict of interest with this team: " + "; ".join(reasons)
            )

    def sheet_key(self):
        return {
            "interview": self.interview,
            "team": self.team,
            "interviewer": self.request.user,
        }

    def blocks(self):
        return rubric_blocks(self.interview)

    def todo(self):
        return rows_for(self.request.user, self.interview)

    def list_url(self):
        return reverse("interviews:my_interviews", kwargs={"slug": self.tournament.slug})

    def sheet_url(self, page=""):
        return score_url(self.interview, self.team, f"score_{page}" if page else "score")

    def reopen_request(self):
        league = self.interview.league
        text = (
            f"{self.request.user.email} asks to reopen their interview score of "
            f"{self.team.name} ({league.abbrev})."
        )
        return managers(league.tournament, Cap.INTERVIEWS_CONFIGURE, league.league_type), text


class ScoreFormView(_ScoreMixin, SheetFormView):
    template_name = "interviews/score_form.html"

    def page_context(self, sheet):
        return {"league": self.interview.league, "interview": self.interview}


class ScoreSaveView(_ScoreMixin, SheetSaveView):
    pass


class ScoreSubmitView(_ScoreMixin, SheetSubmitView):
    pass


class ScoreConflictView(_ScoreMixin, SheetConflictView):
    pass


class ScoreAskReopenView(_ScoreMixin, SheetAskReopenView):
    pass
