"""Reviewing a document: the side-by-side scoring form of one team, the file download that goes
with it, and the "My reviews" to-do page.

Who may review what is set on the Reviewers tab (``documents.reviewers``): a ``ReviewAssignment``
gives a reviewer rubric sections, for all teams or some. A reviewer is never shown a team they
have a conflict of interest with (``documents.conflicts``), unless a host confirmed them for it."""

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import models, transaction
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.generic import TemplateView, View

from core.archive import locks_tournament
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    RoleRequiredMixin,
    TournamentScopedMixin,
)
from core.models import Team
from core.roles import Cap
from core.web.nav import safe_next_url
from documents.blocks import render_blocks
from documents.conflicts import is_conflicted
from documents.file_serving import serve_file
from documents.models import (
    Document,
    Review,
    ReviewAssignment,
    ReviewBlock,
    Reviewer,
    Submission,
    SubmissionFile,
)
from documents.review_changes import changed_block_ids, reopen_returned
from documents.review_todo import (
    next_unfinished,
    review_cards,
    review_path,
    rows_for,
)
from documents.scoring_views import (
    AskReopenMixin,
    DeclareConflictMixin,
    ReviewRejected,
    clear_conflict_record,
    draft_changed,
    draft_is_current,
    json_object_body,
    missing_required,
    notify_reopen_request,
    reopen_record,
    save_draft_item,
    scoring_form_context,
    send_reopened,
)


class _LeagueDocumentMixin(LeagueScopedMixin):
    """``self.config``: the document of the ``pk`` URL kwarg, one of this league's (404 for any
    other)."""

    @cached_property
    def config(self):
        return get_object_or_404(Document, league=self.league, pk=self.kwargs["pk"])


class _ReviewerRequiredMixin(RoleRequiredMixin, _LeagueDocumentMixin):
    """Users who review in this league (a ``Reviewer`` row). Organizers who do not review get
    403: they read reviews on the Open view."""

    required_role = "document reviewers"  # a key of core.mixins, which has the sentence

    def review_page(self, page, **extra):
        return review_path(page, self.tournament, self.league, pk=self.config.pk, **extra)

    def has_required_role(self, user, tournament) -> bool:
        return Reviewer.objects.filter(user=user, league=self.league).exists()


class _ReviewerOrHostRequiredMixin(_ReviewerRequiredMixin):
    """Organizers who configure this league's documents (``Cap.DOCS_CONFIGURE``) as well as its
    reviewers: for the file download only, which the Open view shows too."""

    required_role = "hosts and document reviewers"  # not translated: a key of core.mixins

    def can_configure_docs(self) -> bool:
        return Cap.DOCS_CONFIGURE in self.staff.caps(self.league)

    def has_required_role(self, user, tournament) -> bool:
        return bool(self.staff.caps(self.league) & {Cap.DOCS_CONFIGURE, Cap.DOCS_REVIEW})


def _assigned_block_ids(user, config, team=None):
    """The ids of the rubric sections of ``config`` that ``user`` is assigned to review.

    Only assigned reviewers cover a document: with no assignment the set is empty. With
    ``team=None`` it is every section the reviewer has any assignment for; with a team, those
    assigned for that team or for all teams."""
    if not user.is_authenticated:
        return set()
    assignments = ReviewAssignment.objects.filter(
        review_block__document=config, reviewer__user=user
    )
    if team is not None:
        assignments = assignments.filter(models.Q(team=team) | models.Q(team__isnull=True))
    return set(assignments.values_list("review_block_id", flat=True))


NOT_ASSIGNED_MESSAGE = gettext_lazy("You are not assigned to review this team.")
CONFLICT_DECLARED_MESSAGE = gettext_lazy("You declared a conflict with this team.")


def _refuse_if_conflicted(user, config, team):
    if Review.objects.filter(
        submission__document=config,
        submission__team=team,
        reviewer=user,
        conflict_declared_at__isnull=False,
    ).exists():
        raise PermissionDenied(CONFLICT_DECLARED_MESSAGE)
    if reasons := is_conflicted(user, config, team):
        raise PermissionDenied(
            _("You have a conflict of interest with this team: %(reasons)s")
            % {"reasons": "; ".join(reasons)}
        )


def _review_questions(config, allowed_block_ids):
    """Every rubric question of ``config`` in the sections ``allowed_block_ids``, each with its
    section."""
    blocks = ReviewBlock.objects.filter(document=config, id__in=allowed_block_ids).prefetch_related(
        "questions"
    )
    return [
        {"question": question, "block": block}
        for block in blocks
        for question in block.questions.all()
    ]


class MyReviewsView(TournamentScopedMixin, TemplateView):
    """The reviewer's one to-do page: a card per document of every league the signed-in user holds
    a ``Reviewer`` row for, one row per team to review with their own progress
    (``documents.review_todo``).

    Like "My schedule", a user with nothing to list gets a 404, hosts included: theirs is the
    Documents hub. A reviewer row counts as visibility on a private tournament."""

    template_name = "documents/my_reviews.html"

    def dispatch(self, request, *args, **kwargs):
        has_grant = (
            request.user.is_authenticated
            and Reviewer.objects.filter(
                user=request.user, league__tournament=self.tournament
            ).exists()
        )
        if not has_grant:
            self.ensure_visible(request)
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            raise Http404(_("You are not a document reviewer in this tournament."))
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["cards"] = review_cards(self.request.user, self.tournament)
        return ctx


SUBMITTED_MESSAGE = gettext_lazy("This review was submitted. Ask an organizer to reopen it.")
NEWER_VERSION_MESSAGE = gettext_lazy(
    "The team handed in a newer version. Reload the page to see what changed, then continue."
)
OUTDATED_PAGE_MESSAGE = gettext_lazy("This page is out of date. Reload it, then submit again.")


def submit_review(review, rows) -> list[dict]:
    """Submit ``review`` (the caller saves) unless a required question of ``rows`` has no score:
    then nothing is set and the missing ones are returned."""
    missing = missing_required(review, rows)
    if not missing:
        review.submitted_at = timezone.now()
        review.reviewed_version = review.submission.submitted_version()
    return missing


class _ReviewTeamMixin(_ReviewerRequiredMixin):
    """The team of a review URL, only when it handed in a version; a reviewer sees what their
    assignments cover."""

    def my_reviews_url(self) -> str:
        return reverse("documents:my_reviews", kwargs={"slug": self.tournament.slug})

    def submitted_team(self):
        """``(team, submission)`` of the URL: 404 unless the team handed in a version."""
        team = self._team()
        return team, self.submission_of(team)

    def submission_of(self, team):
        submission = Submission.objects.filter(document=self.config, team=team).first()
        if submission is None or submission.submitted_version() is None:
            raise Http404(_("This team has not submitted this document."))
        return submission

    def _team(self):
        return get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.league)

    def load_team(self, request):
        """``(team, submission, allowed_block_ids)``: the sections the caller is assigned to for
        this team (403 with none). Writes nothing."""
        team = self._team()
        _refuse_if_conflicted(request.user, self.config, team)
        submission = self.submission_of(team)
        allowed_block_ids = _assigned_block_ids(request.user, self.config, team=team)
        if not allowed_block_ids:
            raise PermissionDenied(NOT_ASSIGNED_MESSAGE)
        return team, submission, allowed_block_ids


class ReviewFormView(_ReviewTeamMixin, View):
    """One team's scoring page, for the assigned reviewer only: the team's hand-in beside one
    clickable score bar per rubric question of the sections they are assigned to. Organizers who
    do not review get 403 and use the Open view. Opening it writes nothing and only a team with
    a submitted version has a page; the first save (``ReviewSaveView``) creates the review. Only
    submitted reviews count in the scores."""

    template_name = "documents/review_form.html"

    def get(self, request, *args, **kwargs):
        team, submission, allowed_block_ids = self.load_team(request)
        review = Review.objects.filter(
            submission=submission, reviewer=request.user
        ).first() or Review(submission=submission, reviewer=request.user)
        return self._render(request, team, submission, review, allowed_block_ids=allowed_block_ids)

    def _render(self, request, team, submission, review, *, allowed_block_ids):
        rows = _review_questions(self.config, allowed_block_ids)
        # The team's submitted hand-in, read-only. The team's draft is never shown.
        newest = submission.submitted_version()
        answer_blocks = render_blocks(self.config, submission, newest)
        # A review made on an older version: the sections whose answers changed since are marked.
        newer = review.reviewed_version_id not in (None, newest.pk)
        changed = (
            changed_block_ids(self.config, review.reviewed_version, newest) if newer else set()
        )
        for block in answer_blocks:
            block["changed"] = block["block_id"] in changed
        tournament_archived = self.tournament.is_archived
        back_url, back_label = self.my_reviews_url(), _("My reviews")
        todo = rows_for(request.user, self.config)
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "league": self.league,
                "document": self.config,
                "team": team,
                "submission": submission,
                **scoring_form_context(todo, team.pk, rows, review),
                "back_url": back_url,
                "back_label": back_label,
                "outline": [
                    {
                        "id": block["block_id"],
                        "title": block.get("title") or "",
                        "changed": block["changed"],
                    }
                    for block in answer_blocks
                ],
                "changed": newer,
                "changed_count": len(changed),
                "newest_late": newest.late,
                "version_id": newest.pk,
                "answer_blocks": answer_blocks,
                "is_reviewer": not tournament_archived,
                "ask_reopen_url": self.review_page("ask_reopen", team_pk=team.pk),
                "conflict_url": self.review_page("conflict", team_pk=team.pk),
            },
        )


class _ReviewWriteView(_ReviewTeamMixin, View):
    """A JSON write on one team's review: refused for the unassigned (403), committed under the
    tournament lock (an archived tournament answers 423), the review row created only here."""

    @staticmethod
    def _body(request) -> dict | None:
        return json_object_body(request)

    def _json(self, request) -> dict:
        body = json_object_body(request)
        if body is None:
            raise ReviewRejected(_("Could not read the request."))
        return body

    @staticmethod
    def _shown_version(body) -> str | None:
        """The ``version`` (pk of the newest version the page showed) of a JSON object body;
        ``None`` when the caller does not say (no body, not a JSON object, no ``version``)."""
        shown = body.get("version") if body else None
        return None if shown in (None, "") else str(shown)

    def _write(self, request, apply):
        """Lock or create the caller's review, run ``apply(review, rows_or_None)``, save."""
        _team, submission, allowed_block_ids = self.load_team(request)
        try:
            with transaction.atomic():
                review, _created = Review.objects.select_for_update().get_or_create(
                    submission=submission, reviewer=request.user
                )
                if review.submitted_at:
                    return JsonResponse({"error": SUBMITTED_MESSAGE}, status=409)
                return apply(review, allowed_block_ids)
        except ReviewRejected as exc:
            return JsonResponse({"error": str(exc)}, status=400)


class ReviewSaveView(_ReviewWriteView):
    """One score or comment of a draft review, saved as the reviewer works. A save into a review
    that already has its ``reviewed_version`` is always welcome, also from a page that shows an
    older version than the newest (a reopened review is meant to be worked on). The save that
    gives a review its ``reviewed_version`` is refused when the page shows another version than
    the newest: it would record changes the reviewer never saw as seen."""

    @locks_tournament
    def post(self, request, *args, **kwargs):
        def apply(review, allowed_block_ids):
            body = self._json(request)
            newest = review.submission.submitted_version()
            if review.reviewed_version_id is None:
                shown = self._shown_version(body)
                if shown is not None and shown != str(newest.pk):
                    transaction.set_rollback(True)  # a review created by this call is not kept
                    return JsonResponse({"error": NEWER_VERSION_MESSAGE}, status=409)
            rows = _review_questions(self.config, allowed_block_ids)
            if review.reviewed_version_id is None:
                review.reviewed_version = newest
            return save_draft_item(request, body, review, rows, allowed_block_ids)

        return self._write(request, apply)


class ReviewSubmitView(_ReviewWriteView):
    """Submit the review: every required question must be scored; from then on it is final
    until an organizer reopens it, or the team hands in a newer version. The page says which
    version it shows (``{"version": <pk>}`` in the body) and the submit is refused when that is
    not the newest, or when it says nothing (an old cached script): submitting would mark
    changes the reviewer never saw as reviewed."""

    @locks_tournament
    def post(self, request, *args, **kwargs):
        def apply(review, allowed_block_ids):
            body = self._body(request)
            shown = self._shown_version(body)
            if shown is None or shown != str(review.submission.submitted_version().pk):
                transaction.set_rollback(True)  # a review created by this call is not kept
                message = NEWER_VERSION_MESSAGE if shown else OUTDATED_PAGE_MESSAGE
                return JsonResponse({"error": message}, status=409)
            rows = _review_questions(self.config, allowed_block_ids)
            if not draft_is_current(request, review, body):
                return draft_changed()
            missing = submit_review(review, rows)
            if missing:
                transaction.set_rollback(True)  # a review created by this call is not kept
                return JsonResponse({"missing": missing}, status=400)
            review.save()
            following = next_unfinished(
                rows_for(request.user, self.config), after_team_id=int(self.kwargs["team_pk"])
            )
            return JsonResponse(
                {
                    "submitted_at": review.submitted_at.isoformat(),
                    "next_url": following.url if following else self.my_reviews_url(),
                }
            )

        return self._write(request, apply)


def _status_url(view) -> str:
    return reverse("documents:submissions", kwargs={"slug": view.tournament.slug})


class _OrganizerReviewView(CapabilityRequiredMixin, _LeagueDocumentMixin, View):
    """A POST by those who set up this league's documents on one reviewer's review of a team:
    ``reviewer`` (a user pk) of the URL's team and document."""

    required_caps = Cap.DOCS_CONFIGURE
    http_method_names = ["post"]

    def review(self):
        raw = self.request.POST.get("reviewer", "")
        if not raw.isdecimal():
            raise Http404
        return get_object_or_404(
            Review.objects.select_for_update(of=("self",)).select_related(
                "reviewer", "submission__team", "submission__document"
            ),
            submission__document=self.config,
            submission__team_id=self.kwargs["team_pk"],
            submission__team__league=self.league,
            reviewer_id=raw,
        )

    def back(self):
        return redirect(safe_next_url(self.request) or _status_url(self))


class ReviewReopenView(_OrganizerReviewView):
    """Reopen a submitted review: scores and comments stay, the reviewer can change it and
    submit again, and is told by email."""

    @locks_tournament
    def post(self, request, *args, **kwargs):
        review = self.review()
        if not review.submitted_at or review.conflict_declared_at or review.unassigned_at:
            return HttpResponse(_("That review is not submitted."), status=409)
        reopen_record(review)
        team = review.submission.team
        url = review_path("team", self.tournament, self.league, pk=self.config.pk, team_pk=team.pk)
        # After the tournament lock is released: a slow mail server must not hold it, and a
        # rolled-back reopen must not tell the reviewer.
        transaction.on_commit(lambda: send_reopened(request, review, team, self.config, url))
        messages.success(
            request,
            _("Review reopened. %(email)s will be told.") % {"email": review.reviewer.email},
        )
        return self.back()


class ReviewClearConflictView(_OrganizerReviewView):
    """Clear a conflict a reviewer declared: the team returns to their list with their earlier
    scores (reopened when the team handed in a newer version meanwhile)."""

    @locks_tournament
    def post(self, request, *args, **kwargs):
        review = self.review()
        if not review.conflict_declared_at:
            return HttpResponse(_("No conflict is declared there."), status=409)
        clear_conflict_record(review)
        reopen_returned([review])
        messages.success(
            request,
            _("Conflict cleared. %(team)s is back on %(email)s's list.")
            % {"team": review.submission.team.name, "email": review.reviewer.email},
        )
        return self.back()


class ReviewAskReopenView(AskReopenMixin, _ReviewTeamMixin, View):
    """A reviewer asks the organizers to reopen their own submitted review: in-app notice only,
    no email, once until it is reopened."""

    def form_url(self, team) -> str:
        return self.review_page("team", team_pk=team.pk)

    def check_reopen_target(self, request):
        team, submission, _allowed = self.load_team(request)
        return (
            team,
            lambda: (
                Review.objects.select_for_update()
                .filter(submission=submission, reviewer=request.user)
                .first()
            ),
        )

    def notify_reopen_request(self, record, team):
        notify_reopen_request(record, team, self.config)


class ReviewConflictView(DeclareConflictMixin, _ReviewTeamMixin, View):
    """A reviewer declares a conflict with a team: the team leaves their list, their scores stop
    counting and only an organizer can clear it. The review row is made if there is none."""

    def form_url(self, team) -> str:
        return self.review_page("team", team_pk=team.pk)

    def todo_list_url(self) -> str:
        return self.my_reviews_url()

    def check_conflict_target(self, request):
        team, submission = self.submitted_team()
        if not _assigned_block_ids(request.user, self.config, team=team):
            raise PermissionDenied(NOT_ASSIGNED_MESSAGE)
        return team, lambda: Review.objects.select_for_update().get_or_create(
            submission=submission, reviewer=request.user
        )


class ReviewFileServeView(_ReviewerOrHostRequiredMixin, View):
    """Stream one team's submitted file for a file question to a host or to a reviewer whose
    assignments cover that team (the rule that shows the answers on ``ReviewFormView``): the
    file of the newest version, never an older one or the team's draft. A team without that
    file, or a reviewer not covering the team, is a 404; a conflicted reviewer gets a 403."""

    def get(self, request, *args, **kwargs):
        submission = get_object_or_404(
            Submission.objects.select_related("team"),
            team_id=kwargs["team_pk"],
            team__league=self.league,
            document=self.config,
        )
        team = submission.team
        if not self.can_configure_docs():
            if not _assigned_block_ids(request.user, self.config, team=team):
                raise Http404
            # Organizers are not bound by the reviewer conflict rule (as on the Open view).
            _refuse_if_conflicted(request.user, self.config, team)
        version = submission.submitted_version()
        kept_files = version.files_for(kwargs["question_id"]) if version else []
        index = request.GET.get("i", "0")
        if not index.isdecimal() or int(index) >= len(kept_files):
            raise Http404
        kept = kept_files[int(index)]
        # Kept in storage while a version has it, whatever the team's draft does.
        try:
            file = SubmissionFile(file=kept["name"]).file.open("rb")
        except FileNotFoundError as exc:
            raise Http404(_("Document file is missing from storage.")) from exc
        return serve_file(request, file, kept["name"], kept["original_name"])
