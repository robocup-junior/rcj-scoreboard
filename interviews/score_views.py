"""The interviewer's pages: "My interviews" and the score form of one assigned team, with its
autosave, submit, declare-conflict and ask-to-reopen endpoints.

The form is the documents review form's scores pane (``documents/_review_scores.html`` and
``review_form.js``) and follows its JSON contract: a save posts ``{kind, key, value}``, a submit
answers ``{missing: [...]}`` (400) or ``{submitted_at, next_url}``. Only the interviewer the team
is assigned to opens and writes their own score; a submitted score is final until an organizer
reopens it."""

import json

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.views.generic import TemplateView, View

from core.archive import locks_tournament
from core.context_processors import my_interviews_url
from core.mixins import RoleRequiredMixin, TournamentScopedMixin
from core.models import PendingToast, StaffGrant, Team, TournamentMembership, User
from core.roles import ROLES, Cap
from documents.conflicts import conflict_reasons
from documents.review import ReviewRejected, missing_required, save_review_item
from documents.review_todo import neighbours, next_unfinished
from interviews.interviewer import interview_cards, interview_sports, rows_for, score_url
from interviews.models import Interview, InterviewAssignment, InterviewBlock, InterviewScore

NOT_ASSIGNED_MESSAGE = "You are not assigned to interview this team."
CONFLICT_DECLARED_MESSAGE = "You declared a conflict with this team."
SUBMITTED_MESSAGE = "This score was submitted. Ask an organizer to reopen it."
REASON_MAX_LENGTH = 300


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
        return ctx


class _ScoreMixin(RoleRequiredMixin):
    """One team of one interview, for interviewers of its sport (403 for anyone else; 404 for
    an interview or team not in this tournament)."""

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
        return Cap.INTERVIEW_SCORE in self.staff.caps(self.interview.league)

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
        before, after = neighbours(todo, self.team.pk)
        unfinished = next_unfinished(todo, after_team_id=self.team.pk)
        questions = [
            {**row, "value": score.scores.get(str(row["question"].id), "")} for row in self.rows()
        ]
        return render(
            request,
            "interviews/score_form.html",
            {
                "tournament": self.tournament,
                "league": self.interview.league,
                "interview": self.interview,
                "team": self.team,
                "review": score,
                "questions": questions,
                "scored": sum(1 for row in questions if row["value"] != ""),
                "total_questions": len(questions),
                "back_url": _my_interviews_url(self.tournament),
                "prev_url": before.url if before else None,
                "next_url": after.url if after else None,
                "next_unfinished_url": unfinished.url if unfinished else None,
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
            try:
                body = json.loads(request.body)
            except ValueError:
                body = None
            if not isinstance(body, dict):
                raise ReviewRejected("Could not read the request.")
            block_ids = {row["block"].id for row in rows}
            save_review_item(
                score,
                rows,
                block_ids,
                body.get("kind"),
                str(body.get("key", "")),
                body.get("value"),
            )
            score.save()
            scored = sum(1 for row in rows if str(row["question"].id) in score.scores)
            return JsonResponse({"saved": True, "scored": scored, "total": len(rows)})

        return self.write(apply)


class ScoreSubmitView(_ScoreWriteView):
    """Submit the score: every required question must be scored. From then on it is final
    until an organizer reopens it."""

    @locks_tournament
    def post(self, request, *args, **kwargs):
        def apply(score, rows):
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


class ScoreConflictView(_ScoreMixin, View):
    """The interviewer declares a conflict with the team: it leaves their list, their score
    stops counting, and only an organizer can clear it."""

    http_method_names = ["post"]

    @locks_tournament
    def post(self, request, *args, **kwargs):
        self.check_assigned(declared_ok=True)
        reason = request.POST.get("reason", "").strip()
        if not reason or len(reason) > REASON_MAX_LENGTH:
            messages.error(request, f"Say why in at most {REASON_MAX_LENGTH} characters.")
            return redirect(self.score_page("score"))
        score, _created = InterviewScore.objects.select_for_update().get_or_create(
            interview=self.interview, team=self.team, interviewer=request.user
        )
        if not score.conflict_declared_at:
            score.conflict_declared_at = timezone.now()
            score.conflict_reason = reason
            score.save(update_fields=["conflict_declared_at", "conflict_reason", "updated_at"])
        messages.success(request, f"Conflict declared. {self.team.name} is off your list.")
        return redirect(_my_interviews_url(self.tournament))


def _interview_managers(league):
    """Active users who set up this league's interviews: the tournament's hosts and holders of
    a role of the league's sport with ``Cap.INTERVIEWS_CONFIGURE``."""
    roles = [
        key
        for key, role in ROLES.items()
        if role.sport == league.league_type and Cap.INTERVIEWS_CONFIGURE in role.caps
    ]
    host_ids = TournamentMembership.objects.filter(
        tournament=league.tournament, role=TournamentMembership.Role.HOST
    ).values_list("user_id", flat=True)
    grant_ids = StaffGrant.objects.filter(tournament=league.tournament, role__in=roles).values_list(
        "user_id", flat=True
    )
    return User.objects.filter(is_active=True, pk__in=[*host_ids, *grant_ids])


class ScoreAskReopenView(_ScoreMixin, View):
    """The interviewer asks the organizers to reopen their submitted score: an in-app notice to
    each organizer, once until it is reopened."""

    http_method_names = ["post"]

    @locks_tournament
    def post(self, request, *args, **kwargs):
        self.check_assigned()
        back = redirect(self.score_page("score"))
        score = (
            InterviewScore.objects.select_for_update()
            .filter(interview=self.interview, team=self.team, interviewer=request.user)
            .first()
        )
        if score is None or not score.submitted_at:
            messages.info(request, "Only a submitted score can be reopened.")
            return back
        if score.reopen_requested_at is None:
            score.reopen_requested_at = timezone.now()
            score.save(update_fields=["reopen_requested_at", "updated_at"])
            text = (
                f"{request.user.email} asks to reopen their interview score of "
                f"{self.team.name} ({self.interview.league.abbrev})."
            )
            PendingToast.objects.bulk_create(
                PendingToast(recipient=user, level=PendingToast.Level.INFO, text=text)
                for user in _interview_managers(self.interview.league)
            )
        messages.success(request, "Organizers were told.")
        return back
