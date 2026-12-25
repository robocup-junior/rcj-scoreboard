"""Reviewing a document: the "My reviews" to-do page, the side-by-side scoring form of one team
with its writes (``documents.sheet_views``), and the download of a handed-in file.

Who may review what is set on the Reviewers tab (``documents.reviewers``): a ``ReviewAssignment``
gives a reviewer rubric sections, for all teams or some. A reviewer is never shown a team they
have a conflict of interest with (``documents.conflicts``), unless a host confirmed them for it."""

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import models
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils.functional import cached_property
from django.views.generic import TemplateView, View

from core.mixins import LeagueScopedMixin, RoleRequiredMixin, TournamentScopedMixin
from core.models import Team
from core.people.managers import managers
from core.roles import Cap
from documents.blocks import render_blocks
from documents.conflicts import is_conflicted
from documents.file_serving import open_or_404, serve_file
from documents.models import (
    Document,
    Review,
    ReviewAssignment,
    Reviewer,
    Submission,
    SubmissionFile,
)
from documents.review_changes import changed_block_ids
from documents.review_todo import review_cards, review_path, rows_for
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

NEWER_VERSION_MESSAGE = (
    "The team handed in a newer version. Reload the page to see what changed, then continue."
)
OUTDATED_PAGE_MESSAGE = "This page is out of date. Reload it, then submit again."


class _ReviewerRequiredMixin(RoleRequiredMixin, LeagueScopedMixin):
    """Users who review in this league (a ``Reviewer`` row), on ``self.config``, the document of
    the URL. Organizers who do not review get 403: they read reviews on the Open view."""

    required_role = "document reviewers"

    def has_required_role(self) -> bool:
        return Reviewer.objects.filter(user=self.request.user, league=self.league).exists()

    @cached_property
    def config(self):
        return get_object_or_404(Document, league=self.league, pk=self.kwargs["pk"])


def _assigned_block_ids(user, config, team) -> set[int]:
    """The ids of the rubric sections of ``config`` that ``user`` is assigned to review for
    ``team`` or for all teams. Only assigned reviewers cover a document."""
    return set(
        ReviewAssignment.objects.filter(
            models.Q(team=team) | models.Q(team__isnull=True),
            review_block__document=config,
            reviewer__user=user,
        ).values_list("review_block_id", flat=True)
    )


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
            self.ensure_visible()
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            raise Http404("You are not a document reviewer in this tournament.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["cards"] = review_cards(self.request.user, self.tournament)
        return ctx


class _ReviewSheetMixin(_ReviewerRequiredMixin, SheetMixin):
    """The caller's review of the URL's team, which must have handed in a version. A reviewer
    scores the rubric sections their assignments cover."""

    sheet_model = Review
    noun = "review"

    @cached_property
    def team(self):
        return get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.league)

    @cached_property
    def submission(self):
        submission = Submission.objects.filter(document=self.config, team=self.team).first()
        if submission is None or submission.submitted_version() is None:
            raise Http404("This team has not submitted this document.")
        return submission

    @cached_property
    def assigned_ids(self) -> set[int]:
        return _assigned_block_ids(self.request.user, self.config, self.team)

    def check_assigned(self, *, declared_ok=False):
        if not declared_ok:
            _refuse_if_conflicted(self.request.user, self.config, self.team)
        # ``self.submission`` first: 404 when the team handed nothing in.
        if self.submission and not self.assigned_ids:
            raise PermissionDenied("You are not assigned to review this team.")

    def sheet_key(self):
        return {"submission": self.submission, "reviewer": self.request.user}

    def blocks(self):
        return [block for block in rubric_blocks(self.config) if block.pk in self.assigned_ids]

    def todo(self):
        return rows_for(self.request.user, self.config)

    def list_url(self):
        return reverse("documents:my_reviews", kwargs={"slug": self.tournament.slug})

    def sheet_url(self, page="team"):
        return review_path(
            page, self.tournament, self.league, pk=self.config.pk, team_pk=self.team.pk
        )

    def reopen_request(self):
        text = (
            f"{self.request.user.email} asks to reopen their review of {self.team.name} "
            f"({self.config.name})."
        )
        league = self.league
        return managers(league.tournament, Cap.DOCS_CONFIGURE, league.league_type), text

    def stamp(self, review, body, *, submitting):
        """A review records the version it was made on, so a page that shows another than the
        newest may not set it: that would mark changes the reviewer never saw as seen. A submit
        always sets it and must say what it shows (``version``); a save sets it once, and is
        welcome from an older page after that (a reopened review is meant to be worked on)."""
        shown = body.get("version")
        if submitting and shown in (None, ""):
            return OUTDATED_PAGE_MESSAGE
        if submitting or review.reviewed_version_id is None:
            newest = self.submission.submitted_version()
            if shown not in (None, "") and str(shown) != str(newest.pk):
                return NEWER_VERSION_MESSAGE
            review.reviewed_version = newest
        return ""


class ReviewFormView(_ReviewSheetMixin, SheetFormView):
    """The scoring page: the team's newest submitted version (never its draft) beside the score
    form."""

    template_name = "documents/review_form.html"

    def page_context(self, review):
        newest = self.submission.submitted_version()
        answer_blocks = render_blocks(self.config, self.submission, newest)
        # A review made on an older version: the sections whose answers changed since are marked.
        newer = review.reviewed_version_id not in (None, newest.pk)
        changed = (
            changed_block_ids(self.config, review.reviewed_version, newest) if newer else set()
        )
        for block in answer_blocks:
            block["changed"] = block["block_id"] in changed
        return {
            "league": self.league,
            "document": self.config,
            "submission": self.submission,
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
        }


class ReviewSaveView(_ReviewSheetMixin, SheetSaveView):
    pass


class ReviewSubmitView(_ReviewSheetMixin, SheetSubmitView):
    pass


class ReviewConflictView(_ReviewSheetMixin, SheetConflictView):
    pass


class ReviewAskReopenView(_ReviewSheetMixin, SheetAskReopenView):
    pass


class ReviewFileServeView(_ReviewerRequiredMixin, View):
    """Stream one team's submitted file for a file question to a host or to a reviewer whose
    assignments cover that team (the rule that shows the answers on ``ReviewFormView``): the
    file of the newest version, never an older one or the team's draft. A team without that
    file, or a reviewer not covering the team, is a 404; a conflicted reviewer gets a 403."""

    required_role = "hosts and document reviewers"

    def has_required_role(self) -> bool:
        return bool(self.staff.caps(self.league) & {Cap.DOCS_CONFIGURE, Cap.DOCS_REVIEW})

    def get(self, request, *args, **kwargs):
        submission = get_object_or_404(
            Submission.objects.select_related("team"),
            team_id=kwargs["team_pk"],
            team__league=self.league,
            document=self.config,
        )
        team = submission.team
        if Cap.DOCS_CONFIGURE not in self.staff.caps(self.league):
            if not _assigned_block_ids(request.user, self.config, team):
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
        file = open_or_404(SubmissionFile(file=kept["name"]).file)
        return serve_file(request, file, kept["name"], kept["original_name"])
