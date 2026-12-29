"""Organizers' read-only review overview page (split from ``documents.review``)."""

from decimal import Decimal

from django.db import models
from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.utils.translation import gettext as _
from django.views import View

from core.mixins import CapabilityRequiredMixin
from core.models import Team, User
from core.roles import Cap
from documents.blocks import render_blocks
from documents.graphs.rubric import breakdowns
from documents.models import Review, ReviewAssignment, ReviewBlock, Reviewer, Submission
from documents.review import _LeagueDocumentMixin, _status_url
from documents.scoring import is_scored, question_top
from documents.submissions import ReviewerProgress, review_state


class ReviewOverviewView(CapabilityRequiredMixin, _LeagueDocumentMixin, View):
    """The organizers' read-only "Open" page of one team's hand-in: the newest submitted version
    beside a table of every reviewer's scores (one column each, and the document's score from its
    scoring graph) and comments. Reviews that do not count (a declared conflict, an unassigned or
    removed reviewer) stay visible, greyed with the reason. Writes nothing; only for a team that
    handed in."""

    required_caps = Cap.DOCS_CONFIGURE
    template_name = "documents/review_overview.html"

    def get(self, request, *args, **kwargs):
        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.league)
        submission = Submission.objects.filter(document=self.config, team=team).first()
        newest = submission.submitted_version() if submission else None
        if newest is None:
            raise Http404(_("This team has not submitted this document."))
        blocks = list(
            ReviewBlock.objects.filter(document=self.config).prefetch_related("questions")
        )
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
                "status_url": _status_url(self),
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
        questions_of = {b.pk: [str(q.pk) for q in b.questions.all()] for b in blocks}
        all_questions = [q for ids in questions_of.values() for q in ids]
        columns = []
        for user in User.objects.filter(pk__in=user_ids).order_by("email"):
            review = reviews.get(user.pk)
            reason, unassigned = "", False
            if review and review.conflict_declared_at:
                reason = (
                    _("Declared a conflict: %(reason)s") % {"reason": review.conflict_reason}
                    if review.conflict_reason
                    else _("Declared a conflict")
                )
            elif review and (
                review.unassigned_at or user.pk not in assigned or user.pk not in holders
            ):
                unassigned = True
                reason = (
                    _("No longer assigned to this team")
                    if user.pk in holders
                    else _("No longer a reviewer")
                )
            scores = (review.scores if review else None) or {}
            answered = sum(1 for q in all_questions if is_scored(scores.get(q)))
            if review and review.conflict_declared_at:
                state = "conflict_declared"
            else:
                state = review_state(review, newest.pk, answered)
            mine = [
                q for block_id in assigned.get(user.pk, ()) for q in questions_of.get(block_id, ())
            ]
            progress = ReviewerProgress(
                reviewer=user,
                state=state,
                answered=answered,
                total=len(mine) or len(all_questions),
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
    questions = [q for block in blocks for q in block.questions.all()]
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
