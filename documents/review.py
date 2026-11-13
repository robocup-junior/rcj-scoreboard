"""Reviewing a document: the queue of a document's hand-ins, the side-by-side scoring form of one
team, the file download that goes with it, and the "My reviews" list.

Who may review what is set on the Reviewers tab (``documents.reviewers``): a ``ReviewAssignment``
gives a reviewer rubric sections, for all teams or some. A reviewer is never shown a team they
have a conflict of interest with (``documents.conflicts``), unless a host confirmed them for it."""

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import models
from django.http import FileResponse, Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.views.generic import TemplateView, View

from core.archive import locks_tournament
from core.mixins import LeagueScopedMixin, RoleRequiredMixin, TournamentScopedMixin
from core.models import Team
from core.nav import append_next
from core.roles import Cap
from documents.blocks import render_blocks
from documents.conflicts import conflict_reasons, is_conflicted
from documents.models import (
    Document,
    Review,
    ReviewAssignment,
    ReviewBlock,
    Reviewer,
    Submission,
    SubmissionFile,
)
from documents.scoring import allowed_scores
from documents.tabs import settings_path


def review_path(page, tournament, league, *, pk, **extra):
    """URL of a review page (``queue``, ``team``, ``file``) of the document ``pk``."""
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

    ``None`` means "unrestricted, every section": nobody was assigned in this document yet, so a
    reviewer keeps the whole rubric until a host starts assigning. With ``team=None`` it is every
    section the reviewer has any assignment for; with a team, those assigned for that team or for
    all teams."""
    if not user.is_authenticated:
        return set()
    assignments = ReviewAssignment.objects.filter(review_block__document=config)
    if not assignments.exists():
        return None
    assignments = assignments.filter(reviewer__user=user)
    if team is not None:
        assignments = assignments.filter(models.Q(team=team) | models.Q(team__isnull=True))
    return set(assignments.values_list("review_block_id", flat=True))


def _refuse_if_conflicted(user, config, team):
    if reasons := is_conflicted(user, config, team):
        raise PermissionDenied(
            "You have a conflict of interest with this team: " + "; ".join(reasons)
        )


def _covers_team(allowed_block_ids) -> bool:
    """Whether ``_assigned_block_ids(..., team=team)`` lets the reviewer see that team's
    hand-in: unrestricted, or at least one section assigned for that team or all teams."""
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


class ReviewQueueView(_ReviewerOrHostRequiredMixin, TemplateView):
    """Every team that handed in the document, with the caller's own progress on each. A
    reviewer sees no team they are conflicted with; a host sees it, marked. Which questions a
    reviewer scores is set by their assignments (``ReviewFormView``)."""

    template_name = "documents/review_queue.html"

    def get(self, request, *args, **kwargs):
        submissions = (
            Submission.objects.filter(document=self.config)
            .select_related("team")
            .annotate(
                has_files=models.Exists(
                    SubmissionFile.objects.filter(submission=models.OuterRef("pk"))
                )
            )
            .order_by("team__name")
        )
        mine = {
            review.submission_id: review
            for review in Review.objects.filter(
                submission__document=self.config, reviewer=request.user
            )
        }
        is_host = self.can_configure_docs()
        # A host's confirmed assignment of this reviewer to a team lifts that team's conflict.
        confirmed = set(
            ReviewAssignment.objects.filter(
                review_block__document=self.config,
                reviewer__user=request.user,
                conflict_confirmed=True,
                team__isnull=False,
            ).values_list("team_id", flat=True)
        )
        conflicts = {
            team_id: reasons
            for team_id, reasons in conflict_reasons(request.user, self.league, None).items()
            if team_id not in confirmed
        }
        rows = [
            {
                "team": submission.team,
                "submission": submission,
                "review": mine.get(submission.pk),
                "conflict": conflicts.get(submission.team_id),
            }
            for submission in submissions
            if is_host or submission.team_id not in conflicts
        ]
        assigned_ids = None if is_host else _assigned_block_ids(request.user, self.config)
        assigned_block_titles = (
            list(
                ReviewBlock.objects.filter(document=self.config, id__in=assigned_ids).values_list(
                    "title", flat=True
                )
            )
            if assigned_ids is not None
            else None
        )
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "league": self.league,
                "document": self.config,
                "rows": rows,
                "rubric_url": append_next(
                    settings_path(self.tournament, self.config) + "?tab=rubric",
                    request.get_full_path(),
                ),
                "is_host": is_host,
                "assigned_block_titles": assigned_block_titles,
            },
        )


class MyReviewsView(TournamentScopedMixin, TemplateView):
    """The documents of every league the signed-in user holds a ``Reviewer`` row for, each
    linking to its review queue.

    Like "My matches", a user with nothing to list gets a 404, hosts included: theirs is the
    Documents hub. A reviewer row counts as visibility on a private tournament."""

    template_name = "documents/my_reviews.html"

    def dispatch(self, request, *args, **kwargs):
        grants = (
            Reviewer.objects.filter(user=request.user, league__tournament=self.tournament)
            if request.user.is_authenticated
            else Reviewer.objects.none()
        )
        self.grants = list(grants.select_related("league"))
        if not self.grants:
            self.ensure_visible(request)
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            raise Http404("You are not a document reviewer in this tournament.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = sorted((grant.league for grant in self.grants), key=lambda x: (x.order, x.name))
        documents = {}
        for document in Document.objects.on().filter(league__in=leagues):
            documents.setdefault(document.league_id, []).append(document)
        ctx["groups"] = [
            {"league": league, "documents": documents.get(league.pk, [])} for league in leagues
        ]
        return ctx


class ReviewFormView(_ReviewerOrHostRequiredMixin, View):
    """One team's scoring form: the team's hand-in beside one clickable score bar per rubric
    question of the sections the caller is assigned to (a host sees every section, and so does
    a reviewer while nobody is assigned in this document). Every click saves the draft in the
    background (``action=autosave``, answered with JSON); ``action=submit`` stamps
    ``submitted_at``, and from then on the review is final. Only submitted reviews count in
    the scores."""

    template_name = "documents/review_form.html"

    def _load(self, request):
        """``(team, submission, review, allowed_block_ids)``: the start of ``get`` and ``post``."""
        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.league)
        _refuse_if_conflicted(request.user, self.config, team)
        if self.tournament.is_archived:
            # Read-only: show what exists, create nothing (a POST never gets here).
            submission = get_object_or_404(
                Submission.objects.filter(document=self.config), team=team
            )
            review = Review.objects.filter(
                submission=submission, reviewer=request.user
            ).first() or Review(submission=submission, reviewer=request.user)
        else:
            submission, _created = Submission.objects.get_or_create(team=team, document=self.config)
            review, _created = Review.objects.get_or_create(
                submission=submission, reviewer=request.user
            )
        allowed_block_ids = (
            None
            if self.can_configure_docs()
            else _assigned_block_ids(request.user, self.config, team=team)
        )
        return team, submission, review, allowed_block_ids

    def get(self, request, *args, **kwargs):
        team, submission, review, allowed_block_ids = self._load(request)
        return self._render(request, team, submission, review, allowed_block_ids=allowed_block_ids)

    @locks_tournament
    def post(self, request, *args, **kwargs):
        team, submission, review, allowed_block_ids = self._load(request)
        if allowed_block_ids is not None and not allowed_block_ids:
            raise PermissionDenied("You are not assigned to review this team.")
        action = request.POST.get("action")
        if review.submitted_at:
            message = "This review was submitted and can no longer be changed."
            if action == "autosave":
                return JsonResponse({"error": message}, status=409)
            messages.error(request, message)
            return redirect(self.review_page("team", team_pk=team.pk))
        rows = _review_questions(self.config, allowed_block_ids)

        scores = dict(review.scores)
        errors = {}
        for row in rows:
            question = row["question"]
            qid = str(question.id)
            raw = (request.POST.get(qid) or "").strip()
            if not raw:
                scores.pop(qid, None)
                continue
            try:
                numeric = int(raw)
            except ValueError:
                errors[qid] = ["Score must be a whole number."]
                continue
            allowed = allowed_scores(question)
            if numeric not in allowed:
                errors[qid] = [f"Score must be between {allowed[0]} and {allowed[-1]}."]
                continue
            scores[qid] = numeric

        submit = action == "submit"
        if submit and any(
            row["question"].required and str(row["question"].id) not in scores for row in rows
        ):
            errors["__all__"] = ["Every required question must be scored before submitting."]

        if errors and action == "autosave":
            return JsonResponse({"errors": errors}, status=400)
        if errors:
            return self._render(
                request,
                team,
                submission,
                review,
                rows=rows,
                errors=errors,
                status=400,
                allowed_block_ids=allowed_block_ids,
            )

        review.scores = scores
        update_fields = ["scores", "updated_at"]
        if submit:
            review.submitted_at = timezone.now()
            update_fields.append("submitted_at")
        review.save(update_fields=update_fields)
        if action == "autosave":
            return JsonResponse({"saved": True})
        messages.success(request, "Review submitted." if submit else "Draft saved.")
        return redirect(self.review_page("team", team_pk=team.pk))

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
        # The team's hand-in, read-only, for reviewers whose assignments cover this team
        # (hosts always).
        covered = _covers_team(allowed_block_ids)
        answer_blocks = render_blocks(self.config, submission) if covered else None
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
                "questions": rendered,
                "answer_blocks": answer_blocks,
                "versions": versions,
                "shown_version": shown,
                "form_errors": errors.get("__all__") or [],
                "unassigned": allowed_block_ids is not None and not allowed_block_ids,
            },
            status=status,
        )


class ReviewFileServeView(_ReviewerOrHostRequiredMixin, View):
    """Stream one team's uploaded file to a host or to a reviewer whose assignments cover that
    team (the rule that shows the answers on ``ReviewFormView``). A file of another document or
    team, or a reviewer not covering the team, is a 404; a conflicted reviewer gets a 403."""

    def get(self, request, *args, **kwargs):
        document_file = get_object_or_404(
            SubmissionFile.objects.select_related("submission__team"),
            pk=kwargs["file_pk"],
            submission__team_id=kwargs["team_pk"],
            submission__team__league=self.league,
            submission__document=self.config,
        )
        team = document_file.submission.team
        if not self.can_configure_docs() and not _covers_team(
            _assigned_block_ids(request.user, self.config, team=team)
        ):
            raise Http404
        _refuse_if_conflicted(request.user, self.config, team)
        file_field, filename = document_file.file, document_file.original_name
        if request.GET.get("version"):
            # One kept version's file of this question (kept in storage while a version has it).
            if not request.GET["version"].isdecimal():
                raise Http404
            version = get_object_or_404(
                document_file.submission.versions, pk=request.GET["version"]
            )
            kept = version.file_for(document_file.question_id)
            if kept is None:
                raise Http404
            file_field = SubmissionFile(file=kept["name"]).file
            filename = kept["original_name"]
        try:
            return FileResponse(file_field.open("rb"), filename=filename, as_attachment=True)
        except FileNotFoundError as exc:
            raise Http404("Document file is missing from storage.") from exc
