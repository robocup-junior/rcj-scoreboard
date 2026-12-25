"""The organizers' side of one team's review of a document: the read-only page with every
reviewer's scores, and reopening a review or clearing a declared conflict."""

from decimal import Decimal

from django.contrib import messages
from django.db import models, transaction
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.generic import View

from core.archive import locks_tournament
from core.models import Team, User
from core.web.nav import safe_next_url
from documents.blocks import render_blocks
from documents.graphs.rubric import breakdowns
from documents.items import DocumentScopedMixin
from documents.models import Review, ReviewAssignment, Reviewer, Submission
from documents.review_changes import reopen_returned
from documents.review_mail import send_reopened
from documents.review_todo import review_path, reviewer_progress
from documents.scoring import question_top, rubric_blocks


def status_url(tournament) -> str:
    return reverse("documents:submissions", kwargs={"slug": tournament.slug})


def _questions(blocks) -> list:
    return [q for block in blocks for q in block.questions.all()]


class _ReviewAction(DocumentScopedMixin, View):
    """A POST by those who set up this league's documents on one reviewer's review of a team:
    ``reviewer`` (a user pk) of the URL's team and document."""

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
        return redirect(safe_next_url(self.request) or status_url(self.tournament))


class ReviewReopenView(_ReviewAction):
    """Reopen a submitted review: scores and comments stay, the reviewer can change it and
    submit again, and is told by email."""

    @locks_tournament
    def post(self, request, *args, **kwargs):
        review = self.review()
        if not review.submitted_at or review.conflict_declared_at or review.unassigned_at:
            return HttpResponse("That review is not submitted.", status=409)
        review.reopen()
        team = review.submission.team
        url = review_path("team", self.tournament, self.league, pk=self.config.pk, team_pk=team.pk)
        # After the tournament lock is released: a slow mail server must not hold it, and a
        # rolled-back reopen must not tell the reviewer.
        transaction.on_commit(lambda: send_reopened(request, review, team, self.config, url))
        messages.success(request, f"Review reopened. {review.reviewer.email} will be told.")
        return self.back()


class ReviewClearConflictView(_ReviewAction):
    """Clear a conflict a reviewer declared: the team returns to their list with their earlier
    scores (reopened when the team handed in a newer version meanwhile)."""

    @locks_tournament
    def post(self, request, *args, **kwargs):
        review = self.review()
        if not review.conflict_declared_at:
            return HttpResponse("No conflict is declared there.", status=409)
        review.clear_conflict()
        reopen_returned([review])
        messages.success(
            request,
            f"Conflict cleared. {review.submission.team.name} is back on "
            f"{review.reviewer.email}'s list.",
        )
        return self.back()


class ReviewOverviewView(DocumentScopedMixin, View):
    """The organizers' read-only "Open" page of one team's hand-in: the newest submitted version
    beside a table of every reviewer's scores (one column each, and the document's score from its
    scoring graph) and comments. Reviews that do not count (a declared conflict, an unassigned or
    removed reviewer) stay visible, greyed with the reason. Writes nothing; only for a team that
    handed in."""

    template_name = "documents/review_overview.html"

    def get(self, request, *args, **kwargs):
        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.league)
        submission = Submission.objects.filter(document=self.config, team=team).first()
        newest = submission.submitted_version() if submission else None
        if newest is None:
            raise Http404("This team has not submitted this document.")
        blocks = rubric_blocks(self.config)
        columns = self._columns(team, submission, blocks)
        counted = any(column["counts"] for column in columns)
        result = breakdowns(self.config)[team.pk] if counted else None
        score_blocks, overall = _score_table(blocks, columns, result and result["averages"])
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
                "totals": _totals_row(columns, blocks, result, submission),
                "status_url": status_url(self.tournament),
            },
        )

    def _columns(self, team, submission, blocks) -> list[dict]:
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
        newest = submission.submitted_version()
        all_questions = _questions(blocks)
        columns = []
        for user in User.objects.filter(pk__in=user_ids).order_by("email"):
            review = reviews.get(user.pk)
            mine = _questions([b for b in blocks if b.pk in assigned.get(user.pk, ())])
            progress = reviewer_progress(user, review, mine or all_questions, newest.pk)
            review = progress.review
            reason, unassigned = "", False
            if review.conflict_declared_at:
                reason = "Declared a conflict" + (
                    f": {review.conflict_reason}" if review.conflict_reason else ""
                )
            elif review.pk and (
                review.unassigned_at or user.pk not in assigned or user.pk not in holders
            ):
                unassigned = True
                reason = (
                    "No longer assigned to this team"
                    if user.pk in holders
                    else "No longer a reviewer"
                )
            columns.append(
                {
                    "user": user,
                    "name": user.get_full_name() or user.email,
                    "progress": progress,
                    "scores": review.scores,
                    "comments": review.comments,
                    "reason": reason,
                    "counts": bool(review.submitted_at and not reason),
                    "can_reopen_or_clear": not unassigned,
                }
            )
        return columns


def _decimal(raw):
    return None if raw in (None, "") else Decimal(str(raw))


def _score_table(blocks, columns, averages):
    """``(blocks, overall)`` for the scores table: per block its questions (a cell per column
    and the question's combined score from the document's graph, ``averages`` in rubric order or
    ``None``) and the comments on it, in column order; ``overall`` is the overall comments."""
    score_blocks = []
    asked = 0
    for block in blocks:
        questions = []
        for question in block.questions.all():
            cells = []
            for column in columns:
                value = _decimal(column["scores"].get(str(question.pk)))
                cells.append(
                    {
                        "value": None if value is None else value.normalize(),
                        "uncounted": bool(column["reason"]),
                    }
                )
            questions.append(
                {
                    "question": question,
                    "cells": cells,
                    "average": averages[asked] if averages else None,
                    "top": question_top(question),
                }
            )
            asked += 1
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


def _totals_row(columns, blocks, result, submission) -> dict:
    """Each column's total (the sum of its scores to this document's questions; ``None`` with no
    score) and the team's points as Status shows them: what the document's scoring graph gives
    (``result``: its ``breakdowns`` row; ``None`` when no review counts), with the score before the
    late penalty when the graph has a penalty."""
    questions = _questions(blocks)
    cells = []
    for column in columns:
        values = [
            v for q in questions if (v := _decimal(column["scores"].get(str(q.pk)))) is not None
        ]
        cells.append(
            {
                "value": sum(values, Decimal(0)).normalize() if values else None,
                "uncounted": bool(column["reason"]),
            }
        )
    if result is None:
        return {"cells": cells, "average": None}
    return {
        "cells": cells,
        "average": result["score"],
        "raw": result["before_penalty"],
        "penalty": submission.penalty_percent
        if result["before_penalty"] not in (None, result["score"])
        else 0,
    }
