"""Reviewing a document: the side-by-side scoring form of one team, the file download that goes
with it, and the "My reviews" to-do page.

Who may review what is set on the Reviewers tab (``documents.reviewers``): a ``ReviewAssignment``
gives a reviewer rubric sections, for all teams or some. A reviewer is never shown a team they
have a conflict of interest with (``documents.conflicts``), unless a host confirmed them for it."""

import json
import mimetypes
import re
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import models, transaction
from django.http import FileResponse, Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.http import content_disposition_header
from django.views.generic import TemplateView, View

from core.archive import locks_tournament
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    RoleRequiredMixin,
    TournamentScopedMixin,
)
from core.models import Team, User
from core.nav import safe_next_url
from core.roles import Cap
from documents.blocks import render_blocks
from documents.conflicts import is_conflicted
from documents.models import (
    Document,
    Review,
    ReviewAssignment,
    ReviewBlock,
    Reviewer,
    ReviewQuestion,
    Submission,
    SubmissionFile,
)
from documents.review_changes import changed_block_ids, reopen_returned
from documents.review_mail import notify_reopen_request, send_reopened
from documents.review_todo import neighbours, next_unfinished, review_cards, rows_for
from documents.scoring import allowed_scores, question_top
from documents.submissions import ReviewerProgress


def review_path(page, tournament, league, *, pk, **extra):
    """URL of a review page (``team``, ``file``) of the document ``pk``."""
    kwargs = {"slug": tournament.slug, "abbrev": league.abbrev, "pk": pk, **extra}
    return reverse(f"documents:review_{page}", kwargs=kwargs)


class _ReviewerOrHostRequiredMixin(RoleRequiredMixin, LeagueScopedMixin):
    """Staff who configure this league's documents (``Cap.DOCS_CONFIGURE``) and users who review
    it (``Cap.DOCS_REVIEW``, i.e. a ``Reviewer`` row). ``self.config`` is the document of the
    ``pk`` URL kwarg, one of this league's (404 for any other)."""

    required_role = "hosts and document reviewers"

    @cached_property
    def config(self):
        return get_object_or_404(Document, league=self.league, pk=self.kwargs["pk"])

    def review_page(self, page, **extra):
        return review_path(page, self.tournament, self.league, pk=self.config.pk, **extra)

    def can_configure_docs(self) -> bool:
        """Whether the caller may configure this league's documents (sees every section)."""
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


NOT_ASSIGNED_MESSAGE = "You are not assigned to review this team."
CONFLICT_DECLARED_MESSAGE = "You declared a conflict with this team."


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
            "You have a conflict of interest with this team: " + "; ".join(reasons)
        )


def _covers_team(allowed_block_ids) -> bool:
    """Whether the sections of ``_assigned_block_ids(..., team=team)`` let the caller see that
    team's hand-in: ``None`` (an organizer: every section) or at least one assigned section."""
    return allowed_block_ids is None or bool(allowed_block_ids)


def _review_questions(config, allowed_block_ids=None):
    """Every rubric question of ``config``, each with its section, optionally only those of
    ``allowed_block_ids``."""
    blocks = ReviewBlock.objects.filter(document=config).prefetch_related("questions")
    if allowed_block_ids is not None:
        blocks = blocks.filter(id__in=allowed_block_ids)
    return [
        {"question": question, "block": block}
        for block in blocks
        for question in block.questions.all()
    ]


class MyReviewsView(TournamentScopedMixin, TemplateView):
    """The reviewer's one to-do page: a card per document of every league the signed-in user holds
    a ``Reviewer`` row for, one row per team to review with their own progress
    (``documents.review_todo``).

    Like "My matches", a user with nothing to list gets a 404, hosts included: theirs is the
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
            raise Http404("You are not a document reviewer in this tournament.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["cards"] = review_cards(self.request.user, self.tournament)
        return ctx


class ReviewRejected(Exception):
    """A review save the server refuses; the message is shown to the reviewer."""


COMMENT_MAX_LENGTH = 5000
SUBMITTED_MESSAGE = "This review was submitted. Ask an organizer to reopen it."
NEWER_VERSION_MESSAGE = (
    "The team handed in a newer version. Reload the page to see what changed, then continue."
)
OUTDATED_PAGE_MESSAGE = "This page is out of date. Reload it, then submit again."


def save_review_item(review, allowed_block_ids, config, kind, key, value) -> None:
    """Apply one change to ``review`` in memory (the caller saves): ``kind="score"`` sets or, for
    an empty ``value``, removes the score of question ``key``; ``kind="comment"`` does the same
    for the comment of rubric section ``key`` (or ``"overall"``). Only sections the reviewer is
    assigned to (``allowed_block_ids``, ``None`` = all) can be touched; anything else raises
    ``ReviewRejected``."""
    if kind == "score":
        question = next(
            (
                row["question"]
                for row in _review_questions(config, allowed_block_ids)
                if str(row["question"].id) == str(key)
            ),
            None,
        )
        if question is None:
            raise ReviewRejected("This is not a question you review.")
        if value is None or (isinstance(value, str) and not value.strip()):
            review.scores.pop(str(question.id), None)
            return
        if isinstance(value, bool) or not (
            isinstance(value, int)
            or (isinstance(value, str) and value.strip().isdecimal() and len(value.strip()) < 10)
        ):
            raise ReviewRejected("Score must be a whole number.")
        points = int(value)
        allowed = allowed_scores(question)
        if points not in allowed:
            raise ReviewRejected(f"Score must be between {allowed[0]} and {allowed[-1]}.")
        review.scores[str(question.id)] = points
    elif kind == "comment":
        if key != "overall":
            blocks = ReviewBlock.objects.filter(document=config)
            if allowed_block_ids is not None:
                blocks = blocks.filter(id__in=allowed_block_ids)
            if not str(key).isdecimal() or not blocks.filter(pk=key).exists():
                raise ReviewRejected("This is not a section you review.")
        if value is None:
            value = ""
        if not isinstance(value, str):
            raise ReviewRejected("A comment is text.")
        if len(value) > COMMENT_MAX_LENGTH:
            raise ReviewRejected(f"A comment can be at most {COMMENT_MAX_LENGTH} characters.")
        if value.strip():
            review.comments[str(key)] = value
        else:
            review.comments.pop(str(key), None)
    else:
        raise ReviewRejected("Unknown kind of change.")


def submit_review(review, rows) -> list[dict]:
    """Submit ``review`` (the caller saves) unless a required question of ``rows`` has no score:
    then nothing is set and the missing ones are returned."""
    missing = [
        {
            "question_id": str(row["question"].id),
            "title": row["question"].title,
            "block_title": row["block"].title,
        }
        for row in rows
        if row["question"].required and str(row["question"].id) not in review.scores
    ]
    if not missing:
        review.submitted_at = timezone.now()
        review.reviewed_version = review.submission.submitted_version()
    return missing


class _ReviewTeamMixin(_ReviewerOrHostRequiredMixin):
    """The team of a review URL, only when it handed in a version; a reviewer sees what their
    assignments cover."""

    def back_link(self, request) -> tuple[str, str]:
        """Where "back" goes and what it is called: My reviews for a reviewer, else Status."""
        slug = self.tournament.slug
        if Reviewer.objects.filter(user=request.user, league__tournament=self.tournament).exists():
            return reverse("documents:my_reviews", kwargs={"slug": slug}), "My reviews"
        return reverse("documents:submissions", kwargs={"slug": slug}), "Status"

    def submitted_team(self):
        """``(team, submission)`` of the URL: 404 unless the team handed in a version."""
        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.league)
        return team, self.submission_of(team)

    def submission_of(self, team):
        submission = Submission.objects.filter(document=self.config, team=team).first()
        if submission is None or submission.submitted_version() is None:
            raise Http404("This team has not submitted this document.")
        return submission

    def is_reviewer(self, request) -> bool:
        return Reviewer.objects.filter(user=request.user, league=self.league).exists()

    def load_team(self, request):
        """``(team, submission, allowed_block_ids)``. Writes nothing."""
        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.league)
        _refuse_if_conflicted(request.user, self.config, team)
        submission = self.submission_of(team)
        allowed_block_ids = (
            None
            if self.can_configure_docs()
            else _assigned_block_ids(request.user, self.config, team=team)
        )
        if allowed_block_ids is not None and not allowed_block_ids:
            raise PermissionDenied(NOT_ASSIGNED_MESSAGE)
        return team, submission, allowed_block_ids


class ReviewFormView(_ReviewTeamMixin, View):
    """One team's scoring page: the team's hand-in beside one clickable score bar per rubric
    question of the sections the caller is assigned to (a host sees every section, and so does
    a reviewer while nobody is assigned in this document). Opening it writes nothing and only a
    team with a submitted version has a page; the first save (``ReviewSaveView``) creates the
    review. Only submitted reviews count in the scores."""

    template_name = "documents/review_form.html"

    def get(self, request, *args, **kwargs):
        team, submission, allowed_block_ids = self.load_team(request)
        review = Review.objects.filter(
            submission=submission, reviewer=request.user
        ).first() or Review(submission=submission, reviewer=request.user)
        return self._render(request, team, submission, review, allowed_block_ids=allowed_block_ids)

    def _render(
        self,
        request,
        team,
        submission,
        review,
        *,
        rows=None,
        errors=None,
        status=200,
        allowed_block_ids=None,
    ):
        rows = rows if rows is not None else _review_questions(self.config, allowed_block_ids)
        # The team's submitted hand-in, read-only, for reviewers whose assignments cover this
        # team (hosts always). The team's draft is never shown.
        covered = _covers_team(allowed_block_ids)
        newest = submission.submitted_version() if covered else None
        answer_blocks = render_blocks(self.config, submission, newest) if newest else None
        # A review made on an older version: the sections whose answers changed since are marked.
        newer = bool(newest and review.reviewed_version_id not in (None, newest.pk))
        changed = (
            changed_block_ids(self.config, review.reviewed_version, newest) if newer else set()
        )
        for block in answer_blocks or []:
            block["changed"] = block["block_id"] in changed
        versions, shown = [], None
        if covered:
            on_time = submission.on_time_version()
            versions = [
                {"version": v, "on_time": on_time is not None and v.pk == on_time.pk}
                for v in submission.versions.select_related("saved_by")
            ]
            # ``?version=<pk>`` opens one kept version; the newest is the one shown above.
            wanted = request.GET.get("version", "")
            chosen = next((r for r in versions if str(r["version"].pk) == wanted), None)
            if chosen is not None:
                shown = {
                    "version": chosen["version"],
                    "on_time": chosen["on_time"],
                    "blocks": render_blocks(self.config, submission, chosen["version"]),
                }
        errors = errors or {}
        tournament_archived = self.tournament.is_archived
        back_url, back_label = self.back_link(request)
        todo = rows_for(request.user, self.config)
        before, after = neighbours(todo, team.pk)
        unfinished = next_unfinished(todo, after_team_id=team.pk)
        rendered = [
            {
                "question": row["question"],
                "block": row["block"],
                "value": review.scores.get(str(row["question"].id), ""),
                "errors": errors.get(str(row["question"].id)) or [],
            }
            for row in rows
        ]
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "league": self.league,
                "document": self.config,
                "team": team,
                "submission": submission,
                "review": review,
                "back_url": back_url,
                "back_label": back_label,
                "prev_url": before.url if before else None,
                "next_url": after.url if after else None,
                "next_unfinished_url": unfinished.url if unfinished else None,
                "questions": rendered,
                "scored": sum(1 for row in rendered if row["value"] != ""),
                "total_questions": len(rendered),
                "outline": [
                    {
                        "id": block["block_id"],
                        "title": block.get("title") or "",
                        "changed": block["changed"],
                    }
                    for block in answer_blocks or []
                ],
                "changed": newer,
                "changed_count": len(changed),
                "newest_late": bool(newest and newest.late),
                "version_id": newest.pk if newest else "",
                "answer_blocks": answer_blocks,
                "versions": versions,
                "shown_version": shown,
                "form_errors": errors.get("__all__") or [],
                "is_reviewer": self.is_reviewer(request) and not tournament_archived,
                "ask_reopen_url": self.review_page("ask_reopen", team_pk=team.pk),
                "conflict_url": self.review_page("conflict", team_pk=team.pk),
            },
            status=status,
        )


class _ReviewWriteView(_ReviewTeamMixin, View):
    """A JSON write on one team's review: refused for the unassigned (403), committed under the
    tournament lock (an archived tournament answers 423), the review row created only here."""

    def _json(self, request):
        try:
            body = json.loads(request.body)
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise ReviewRejected("Could not read the request.")
        return body

    @staticmethod
    def _shown_version(request) -> str | None:
        """The ``version`` (pk of the newest version the page showed) of a JSON body; ``None``
        when the caller does not say (no body, not a JSON object, no ``version``)."""
        try:
            body = json.loads(request.body)
        except ValueError:
            return None
        shown = body.get("version") if isinstance(body, dict) else None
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
                shown = self._shown_version(request)
                if shown is not None and shown != str(newest.pk):
                    transaction.set_rollback(True)  # a review created by this call is not kept
                    return JsonResponse({"error": NEWER_VERSION_MESSAGE}, status=409)
            save_review_item(
                review,
                allowed_block_ids,
                self.config,
                body.get("kind"),
                str(body.get("key", "")),
                body.get("value"),
            )
            if review.reviewed_version_id is None:
                review.reviewed_version = newest
            review.save()
            rows = _review_questions(self.config, allowed_block_ids)
            scored = sum(1 for row in rows if str(row["question"].id) in review.scores)
            return JsonResponse({"saved": True, "scored": scored, "total": len(rows)})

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
            shown = self._shown_version(request)
            if shown is None or shown != str(review.submission.submitted_version().pk):
                transaction.set_rollback(True)  # a review created by this call is not kept
                message = NEWER_VERSION_MESSAGE if shown else OUTDATED_PAGE_MESSAGE
                return JsonResponse({"error": message}, status=409)
            rows = _review_questions(self.config, allowed_block_ids)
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
                    "next_url": following.url if following else self.back_link(request)[0],
                }
            )

        return self._write(request, apply)


def _status_url(view) -> str:
    return reverse("documents:submissions", kwargs={"slug": view.tournament.slug})


class _OrganizerReviewView(CapabilityRequiredMixin, LeagueScopedMixin, View):
    """A POST by those who set up this league's documents on one reviewer's review of a team:
    ``reviewer`` (a user pk) of the URL's team and document."""

    required_caps = Cap.DOCS_CONFIGURE
    http_method_names = ["post"]

    @cached_property
    def config(self):
        return get_object_or_404(Document, league=self.league, pk=self.kwargs["pk"])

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
            return HttpResponse("That review is not submitted.", status=409)
        now = timezone.now()
        review.submitted_at = None
        review.reopened_at = now
        review.reopen_requested_at = None
        review.save(
            update_fields=["submitted_at", "reopened_at", "reopen_requested_at", "updated_at"]
        )
        team = review.submission.team
        url = review_path("team", self.tournament, self.league, pk=self.config.pk, team_pk=team.pk)
        told = send_reopened(request, review, team, self.config, url)
        email = review.reviewer.email
        if told:
            messages.success(request, f"Review reopened. {email} was told.")
        else:
            messages.warning(request, f"Review reopened. The message to {email} could not be sent.")
        return self.back()


class ReviewClearConflictView(_OrganizerReviewView):
    """Clear a conflict a reviewer declared: the team returns to their list with their earlier
    scores (reopened when the team handed in a newer version meanwhile)."""

    @locks_tournament
    def post(self, request, *args, **kwargs):
        review = self.review()
        if not review.conflict_declared_at:
            return HttpResponse("No conflict is declared there.", status=409)
        review.conflict_declared_at = None
        review.conflict_reason = ""
        review.save(update_fields=["conflict_declared_at", "conflict_reason", "updated_at"])
        reopen_returned([review])
        messages.success(
            request,
            f"Conflict cleared. {review.submission.team.name} is back on "
            f"{review.reviewer.email}'s list.",
        )
        return self.back()


class ReviewAskReopenView(_ReviewTeamMixin, View):
    """A reviewer asks the organizers to reopen their own submitted review: in-app notice only,
    no email, once until it is reopened."""

    http_method_names = ["post"]
    required_role = "document reviewers"

    def has_required_role(self, user, tournament) -> bool:
        return Reviewer.objects.filter(user=user, league=self.league).exists()

    @locks_tournament
    def post(self, request, *args, **kwargs):
        team, submission, _allowed = self.load_team(request)
        back = redirect(self.review_page("team", team_pk=team.pk))
        review = (
            Review.objects.select_for_update()
            .filter(submission=submission, reviewer=request.user)
            .first()
        )
        if review is None or not review.submitted_at:
            messages.info(request, "Only a submitted review can be reopened.")
            return back
        if review.reopen_requested_at is None:
            review.reopen_requested_at = timezone.now()
            review.save(update_fields=["reopen_requested_at", "updated_at"])
            notify_reopen_request(review, team, self.config)
        messages.success(request, "Organizers were told.")
        return back


class ReviewConflictView(_ReviewTeamMixin, View):
    """A reviewer declares a conflict with a team: the team leaves their list, their scores stop
    counting and only an organizer can clear it. The review row is made if there is none."""

    http_method_names = ["post"]
    REASON_MAX_LENGTH = 300
    required_role = "document reviewers"

    def has_required_role(self, user, tournament) -> bool:
        return Reviewer.objects.filter(user=user, league=self.league).exists()

    @locks_tournament
    def post(self, request, *args, **kwargs):
        team, submission = self.submitted_team()
        if not _covers_team(_assigned_block_ids(request.user, self.config, team=team)):
            raise PermissionDenied(NOT_ASSIGNED_MESSAGE)
        reason = request.POST.get("reason", "").strip()
        if not reason or len(reason) > self.REASON_MAX_LENGTH:
            messages.error(
                request,
                f"Say why in at most {self.REASON_MAX_LENGTH} characters.",
            )
            return redirect(self.review_page("team", team_pk=team.pk))
        review, _created = Review.objects.select_for_update().get_or_create(
            submission=submission, reviewer=request.user
        )
        if not review.conflict_declared_at:
            review.conflict_declared_at = timezone.now()
            review.conflict_reason = reason
            review.save(update_fields=["conflict_declared_at", "conflict_reason", "updated_at"])
        messages.success(request, f"Conflict declared. {team.name} is off your list.")
        return redirect(reverse("documents:my_reviews", kwargs={"slug": self.tournament.slug}))


class ReviewOverviewView(CapabilityRequiredMixin, LeagueScopedMixin, View):
    """The organizers' read-only "Open" page of one team's hand-in: the newest submitted version
    beside a table of every reviewer's scores (one column each, plus the average of the reviews
    that count) and comments. Reviews that do not count (a declared conflict, an unassigned or
    removed reviewer) stay visible, greyed with the reason. Writes nothing; only for a team that
    handed in."""

    required_caps = Cap.DOCS_CONFIGURE
    template_name = "documents/review_overview.html"

    @cached_property
    def config(self):
        return get_object_or_404(Document, league=self.league, pk=self.kwargs["pk"])

    def get(self, request, *args, **kwargs):
        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.league)
        submission = Submission.objects.filter(document=self.config, team=team).first()
        newest = submission.submitted_version() if submission else None
        if newest is None:
            raise Http404("This team has not submitted this document.")
        columns = self._columns(team, submission)
        blocks = list(
            ReviewBlock.objects.filter(document=self.config).prefetch_related("questions")
        )
        score_blocks, overall = _score_table(blocks, columns)
        outline = []
        answer_blocks = render_blocks(self.config, submission, newest)
        for block in answer_blocks:
            block["changed"] = False
            outline.append({"id": block["block_id"], "title": block.get("title") or ""})
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "league": self.league,
                "document": self.config,
                "team": team,
                "submission": submission,
                "newest_late": newest.late,
                "answer_blocks": answer_blocks,
                "outline": outline,
                "columns": columns,
                "score_blocks": score_blocks,
                "overall": overall,
                "totals": _totals_row(columns, blocks),
                "status_url": _status_url(self),
                "score_url": review_path(
                    "team", self.tournament, self.league, pk=self.config.pk, team_pk=team.pk
                ),
            },
        )

    def _columns(self, team, submission) -> list[dict]:
        """One column per reviewer who is assigned to this team or has a review of it, by email."""
        assigned: dict[int, set] = {}
        for user_id, block_id in ReviewAssignment.objects.filter(
            models.Q(team=team) | models.Q(team__isnull=True),
            review_block__document=self.config,
        ).values_list("reviewer__user_id", "review_block_id"):
            assigned.setdefault(user_id, set()).add(block_id)
        reviews = {r.reviewer_id: r for r in Review.objects.filter(submission=submission)}
        user_ids = set(assigned) | set(reviews)
        holders = set(
            Reviewer.objects.filter(league=self.league, user_id__in=user_ids).values_list(
                "user_id", flat=True
            )
        )
        question_count = ReviewQuestion.objects.filter(review_block__document=self.config).count()
        question_ids = {
            str(pk)
            for pk in ReviewQuestion.objects.filter(review_block__document=self.config).values_list(
                "pk", flat=True
            )
        }
        users = User.objects.filter(pk__in=user_ids).order_by("email")
        columns = []
        for user in users:
            review = reviews.get(user.pk)
            reason, unassigned = "", False
            if review and review.conflict_declared_at:
                reason = "Declared a conflict" + (
                    f": {review.conflict_reason}" if review.conflict_reason else ""
                )
            elif review and (review.unassigned_at or user.pk not in assigned):
                unassigned = True
                reason = (
                    "No longer assigned to this team"
                    if user.pk in holders
                    else "No longer a reviewer"
                )
            scores = (review.scores if review else None) or {}
            answered = sum(1 for q in question_ids if scores.get(q) not in (None, ""))
            if review and review.conflict_declared_at:
                state = "conflict_declared"
            elif review and review.submitted_at:
                state = "submitted"
            elif answered:
                state = "in_progress"
            else:
                state = "not_started"
            progress = ReviewerProgress(
                reviewer=user,
                state=state,
                answered=answered,
                total=_assigned_question_count(self.config, assigned.get(user.pk))
                or question_count,
                submitted_at=review.submitted_at if review else None,
                conflict_reason=review.conflict_reason if review else "",
                reopen_requested=bool(
                    review and review.reopen_requested_at and review.submitted_at
                ),
            )
            columns.append(
                {
                    "user": user,
                    "name": user.get_full_name() or user.email,
                    "review": review,
                    "progress": progress,
                    "scores": scores,
                    "comments": (review.comments if review else None) or {},
                    "reason": reason,
                    "counts": bool(review and review.submitted_at and not reason),
                    "can_reopen_or_clear": not unassigned,
                }
            )
        return columns


def _assigned_question_count(config, block_ids) -> int:
    if not block_ids:
        return 0
    return ReviewQuestion.objects.filter(
        review_block__document=config, review_block_id__in=block_ids
    ).count()


def _mean(values):
    return sum(values, Decimal(0)) / len(values) if values else None


def _score_table(blocks, columns):
    """``(blocks, overall)`` for the scores table: per block its questions (a cell per column
    and the average of the counting reviews that answered) and the comments on it, in column
    order; ``overall`` is the overall comments."""
    score_blocks = []
    for block in blocks:
        questions = []
        for question in block.questions.all():
            cells, counted = [], []
            for column in columns:
                raw = column["scores"].get(str(question.pk))
                value = None if raw in (None, "") else Decimal(str(raw)).normalize()
                cells.append({"value": value, "uncounted": bool(column["reason"])})
                if value is not None and column["counts"]:
                    counted.append(value)
            questions.append(
                {
                    "question": question,
                    "cells": cells,
                    "average": _mean(counted),
                    "top": question_top(question),
                }
            )
        comments = [
            (column["name"], text, bool(column["reason"]))
            for column in columns
            if (text := column["comments"].get(str(block.pk), "")).strip()
        ]
        score_blocks.append({"block": block, "questions": questions, "comments": comments})
    overall = [
        (column["name"], text, bool(column["reason"]))
        for column in columns
        if (text := column["comments"].get("overall", "")).strip()
    ]
    return score_blocks, overall


def _totals_row(columns, blocks) -> dict:
    """Each column's total (the sum of its scores to this document's questions; ``None`` with no
    score) and the average of the counting reviews' totals."""
    ids = [str(q.pk) for block in blocks for q in block.questions.all()]
    cells, counted = [], []
    for column in columns:
        values = [
            Decimal(str(column["scores"][q]))
            for q in ids
            if column["scores"].get(q) not in (None, "")
        ]
        total = sum(values, Decimal(0)) if values else None
        cells.append({"value": total, "uncounted": bool(column["reason"])})
        if total is not None and column["counts"]:
            counted.append(total)
    return {"cells": cells, "average": _mean(counted)}


class ReviewFileServeView(_ReviewerOrHostRequiredMixin, View):
    """Stream one team's submitted file for a file question to a host or to a reviewer whose
    assignments cover that team (the rule that shows the answers on ``ReviewFormView``): the
    file of the newest version, or of ``?version=<pk>``. Never the team's draft. A team without
    that file, or a reviewer not covering the team, is a 404; a conflicted reviewer gets a 403."""

    def get(self, request, *args, **kwargs):
        submission = get_object_or_404(
            Submission.objects.select_related("team"),
            team_id=kwargs["team_pk"],
            team__league=self.league,
            document=self.config,
        )
        team = submission.team
        if not self.can_configure_docs() and not _covers_team(
            _assigned_block_ids(request.user, self.config, team=team)
        ):
            raise Http404
        _refuse_if_conflicted(request.user, self.config, team)
        if wanted := request.GET.get("version"):
            if not wanted.isdecimal():
                raise Http404
            version = get_object_or_404(submission.versions, pk=wanted)
        else:
            version = submission.submitted_version()
        kept = version.file_for(kwargs["question_id"]) if version else None
        if kept is None:
            raise Http404
        # Kept in storage while a version has it, whatever the team's draft does.
        try:
            file = SubmissionFile(file=kept["name"]).file.open("rb")
        except FileNotFoundError as exc:
            raise Http404("Document file is missing from storage.") from exc
        content_type = inline_type(kept["name"])
        if request.GET.get("inline") != "1" or content_type is None:
            response = FileResponse(file, filename=kept["original_name"], as_attachment=True)
        else:
            response = _ranged_inline(request, file, content_type, kept["original_name"])
            response["X-Frame-Options"] = "SAMEORIGIN"  # the review page embeds it
        response["X-Content-Type-Options"] = "nosniff"
        return response


#: The only Content-Types shown in the browser. Whatever a question's type, anything else
#: (pictures, zips, HTML, SVG, ...) is only ever a download.
_INLINE_TYPES = frozenset({"application/pdf", "video/mp4", "video/webm", "video/quicktime"})


def inline_type(stored_name):
    """The Content-Type to show the file ``stored_name`` with, guessed from its name; ``None``
    when it is not on the inline allowlist."""
    guessed, encoding = mimetypes.guess_type(stored_name)
    return guessed if guessed in _INLINE_TYPES and encoding is None else None


def _parse_range(header, size):
    """``(first, last)`` of a single ``bytes=`` range inside ``size``; ``None`` when the header is
    absent, malformed, multi-range or inverted (the whole file is sent, RFC 9110); ``False``
    when unsatisfiable."""
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", header or "")
    if not match or match.groups() == ("", ""):
        return None
    start, end = match.groups()
    if not start:  # the last N bytes
        length = int(end)
        return (max(size - length, 0), size - 1) if length and size else False
    first = int(start)
    if end and int(end) < first:
        return None
    last = min(int(end), size - 1) if end else size - 1
    return (first, last) if first < size else False


def _ranged_inline(request, file, content_type, filename):
    """``file`` shown inline, honouring one HTTP Range (video players seek with it)."""
    size = file.size
    span = _parse_range(request.headers.get("Range"), size)
    if span is False:
        file.close()
        response = HttpResponse(status=416)
        response["Content-Range"] = f"bytes */{size}"
        return response
    if span is None:
        response = FileResponse(file, content_type=content_type)
    else:
        first, last = span
        file.seek(first)
        response = StreamingHttpResponse(
            _Slice(file, last - first + 1), status=206, content_type=content_type
        )
        response["Content-Length"] = last - first + 1
        response["Content-Range"] = f"bytes {first}-{last}/{size}"
    response["Content-Disposition"] = content_disposition_header(False, filename)
    response["Accept-Ranges"] = "bytes"
    return response


class _Slice:
    """``remaining`` bytes of ``file`` from its position, in chunks; ``close`` (called by the
    response, also for HEAD where nothing is iterated) closes the file."""

    def __init__(self, file, remaining, chunk=64 * 1024):
        self.file, self.remaining, self.chunk = file, remaining, chunk

    def __iter__(self):
        while self.remaining > 0 and (data := self.file.read(min(self.chunk, self.remaining))):
            self.remaining -= len(data)
            yield data

    def close(self):
        self.file.close()
