"""The interviewer's pages: "My interviews" and the score form of one assigned team, with its
autosave, submit, declare-conflict and ask-to-reopen endpoints.

The form is the documents review form's scores pane (``documents/_review_scores.html`` and
``review_form.js``) and follows its JSON contract: a save posts ``{kind, key, value}``, a submit
answers ``{missing: [...]}`` (400) or ``{submitted_at, next_url}``. Only the interviewer the team
is assigned to opens and writes their own score; a submitted score is final until an organizer
reopens it."""

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.views.generic import TemplateView, View

from core.archive import locks_tournament
from core.mixins import RoleRequiredMixin, TournamentScopedMixin
from core.models import PendingToast, Team
from core.roles import Cap
from core.web.context_processors import my_interviews_url
from documents.conflicts import conflict_reasons
from documents.review_todo import next_unfinished
from documents.scoring_views import (
    AskReopenMixin,
    DeclareConflictMixin,
    ReviewRejected,
    docs_managers,
    draft_changed,
    draft_is_current,
    json_object_body,
    missing_required,
    save_draft_item,
    scoring_form_context,
)
from interviews.interviewer import interview_cards, interview_sports, rows_for, score_url
from interviews.models import Interview, InterviewAssignment, InterviewBlock, InterviewScore
from interviews.todo import own_items

NOT_ASSIGNED_MESSAGE = "You are not assigned to interview this team."
CONFLICT_DECLARED_MESSAGE = "You declared a conflict with this team."
SUBMITTED_MESSAGE = "This score was submitted. Ask an organizer to reopen it."


def _my_interviews_url(tournament) -> str:
    return reverse("interviews:my_interviews", kwargs={"slug": tournament.slug})


class MyInterviewsView(TournamentScopedMixin, TemplateView):
    """A card per interview with teams assigned to the signed-in user, one row per team with
    their own progress. Open to whoever the sidebar or the Interviews hub links it for: an
    interviewer, or an organizer with a team assigned; a 404 for anyone else (as My reviews)."""

    template_name = "interviews/my_interviews.html"

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            self.ensure_visible(request)
            return redirect_to_login(request.get_full_path())
        if not (
            my_interviews_url(self.staff, self.tournament.slug)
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
        # The interviewer's to-do "the interview is over, your score is missing", on its row.
        over = {item.url: item for item in own_items(self.request.user, self.tournament)}
        for card in ctx["cards"]:
            for row in card.rows:
                row.over = over.get(row.url)
        return ctx


class _ScoreMixin(RoleRequiredMixin):
    """One team of one interview, for interviewers of its sport (404 for anyone else, as on the
    organizer pages, and for an interview or team not in this tournament; 403 when not assigned)."""

    required_role = "interviewers"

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

    def has_required_role(self, user, tournament) -> bool:
        if Cap.INTERVIEW_SCORE not in self.staff.caps(self.interview.league):
            raise Http404("This interview is not for your sport.")
        return True

    def check_assigned(self, *, declared_ok=False) -> None:
        """403 unless the caller is assigned to the team, has not declared a conflict with it
        (unless ``declared_ok``), and no conflict of interest is found that an organizer has
        not confirmed."""
        user = self.request.user
        assignment = InterviewAssignment.objects.filter(
            interview=self.interview, team=self.team, interviewer=user
        ).first()
        if assignment is None:
            raise PermissionDenied(NOT_ASSIGNED_MESSAGE)
        if not declared_ok and InterviewScore.objects.filter(
            interview=self.interview,
            team=self.team,
            interviewer=user,
            conflict_declared_at__isnull=False,
        ):
            raise PermissionDenied(CONFLICT_DECLARED_MESSAGE)
        reasons = conflict_reasons(user, self.interview.league, [self.team]).get(self.team.pk)
        if reasons and not assignment.conflict_confirmed:
            raise PermissionDenied(
                "You have a conflict of interest with this team: " + "; ".join(reasons)
            )

    def rows(self) -> list[dict]:
        """Every rubric question of the interview, each with its block."""
        blocks = InterviewBlock.objects.filter(interview=self.interview).prefetch_related(
            "questions"
        )
        return [
            {"question": question, "block": block}
            for block in blocks
            for question in block.questions.all()
        ]

    def score_page(self, page) -> str:
        return score_url(self.interview, self.team, page)


class ScoreFormView(_ScoreMixin, View):
    """The score form of one assigned team: a score bar per rubric question, a comment per
    block and an overall comment. Opening it writes nothing; the first save makes the score."""

    def get(self, request, *args, **kwargs):
        self.check_assigned()
        score = InterviewScore.objects.filter(
            interview=self.interview, team=self.team, interviewer=request.user
        ).first() or InterviewScore(interview=self.interview, team=self.team)
        todo = rows_for(request.user, self.interview)
        return render(
            request,
            "interviews/score_form.html",
            {
                "tournament": self.tournament,
                "league": self.interview.league,
                "interview": self.interview,
                "team": self.team,
                **scoring_form_context(todo, self.team.pk, self.rows(), score),
                "back_url": _my_interviews_url(self.tournament),
                "save_url": self.score_page("score_save"),
                "submit_url": self.score_page("score_submit"),
                "conflict_url": self.score_page("score_conflict"),
                "ask_reopen_url": self.score_page("score_ask_reopen"),
                "can_write": not self.tournament.is_archived,
            },
        )


class _ScoreWriteView(_ScoreMixin, View):
    """A JSON write on the caller's score of the team: 403 for the unassigned, 409 once
    submitted, under the tournament lock (an archived tournament answers 423)."""

    http_method_names = ["post"]

    def write(self, apply):
        self.check_assigned()
        try:
            with transaction.atomic():
                score, _created = InterviewScore.objects.select_for_update().get_or_create(
                    interview=self.interview, team=self.team, interviewer=self.request.user
                )
                if score.submitted_at:
                    return JsonResponse({"error": SUBMITTED_MESSAGE}, status=409)
                return apply(score, self.rows())
        except ReviewRejected as exc:
            return JsonResponse({"error": str(exc)}, status=400)


class ScoreSaveView(_ScoreWriteView):
    """One score or comment of a draft, saved as the interviewer works."""

    @locks_tournament
    def post(self, request, *args, **kwargs):
        def apply(score, rows):
            body = json_object_body(request)
            if body is None:
                raise ReviewRejected("Could not read the request.")
            block_ids = {row["block"].id for row in rows}
            return save_draft_item(request, body, score, rows, block_ids)

        return self.write(apply)


class ScoreSubmitView(_ScoreWriteView):
    """Submit the score: every required question must be scored. From then on it is final
    until an organizer reopens it."""

    @locks_tournament
    def post(self, request, *args, **kwargs):
        def apply(score, rows):
            body = json_object_body(request, default_empty=True)
            if body is None or not draft_is_current(request, score, body):
                return draft_changed()
            missing = missing_required(score, rows)
            if missing:
                transaction.set_rollback(True)  # a score made by this call is not kept
                return JsonResponse({"missing": missing}, status=400)
            score.submitted_at = timezone.now()
            score.save()
            following = next_unfinished(
                rows_for(request.user, self.interview), after_team_id=self.team.pk
            )
            next_url = following.url if following else _my_interviews_url(self.tournament)
            return JsonResponse(
                {"submitted_at": score.submitted_at.isoformat(), "next_url": next_url}
            )

        return self.write(apply)


class ScoreConflictView(DeclareConflictMixin, _ScoreMixin, View):
    """The interviewer declares a conflict with the team: it leaves their list, their score
    stops counting, and only an organizer can clear it."""

    def form_url(self, team) -> str:
        return self.score_page("score")

    def todo_list_url(self) -> str:
        return _my_interviews_url(self.tournament)

    def check_conflict_target(self, request):
        self.check_assigned(declared_ok=True)
        return self.team, lambda: InterviewScore.objects.select_for_update().get_or_create(
            interview=self.interview, team=self.team, interviewer=request.user
        )


class ScoreAskReopenView(AskReopenMixin, _ScoreMixin, View):
    """The interviewer asks the organizers to reopen their submitted score: an in-app notice to
    each organizer, once until it is reopened."""

    record_noun = "score"

    def form_url(self, team) -> str:
        return self.score_page("score")

    def check_reopen_target(self, request):
        self.check_assigned()
        return (
            self.team,
            lambda: (
                InterviewScore.objects.select_for_update()
                .filter(interview=self.interview, team=self.team, interviewer=request.user)
                .first()
            ),
        )

    def notify_reopen_request(self, record, team):
        text = (
            f"{self.request.user.email} asks to reopen their interview score of "
            f"{team.name} ({self.interview.league.abbrev})."
        )
        PendingToast.objects.bulk_create(
            PendingToast(recipient=user, level=PendingToast.Level.INFO, text=text)
            for user in docs_managers(self.interview.league, Cap.INTERVIEWS_CONFIGURE)
        )
