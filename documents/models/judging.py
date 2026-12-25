"""What a judge scores and with what: the rubric (sections and questions) and one judge's sheet of
scores for one team. Abstract: a document (``documents.models.review``) and an interview
(``interviews.models``) each have their own tables."""

from django.db import models
from django.utils import timezone

#: The states of a sheet (``JudgeSheet.state``). ``CHANGED`` is a review's only: the team handed
#: in a newer version than the one it was made on.
NOT_STARTED, IN_PROGRESS, SUBMITTED, CHANGED, CONFLICT_DECLARED = (
    "not_started",
    "in_progress",
    "submitted",
    "changed",
    "conflict_declared",
)


class RubricBlock(models.Model):
    """A section of a rubric. ``client_key`` is minted once by the browser-side builder
    (``static/js/review_builder.js``) and never regenerated: it is the identity
    ``documents.rubric.sync_rubric`` compares a posted tree with, since a section added in the
    browser has no pk yet."""

    client_key = models.CharField(max_length=64)
    title = models.CharField(max_length=200)
    weight = models.DecimalField(max_digits=6, decimal_places=2, default=1)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        abstract = True
        ordering = ["order", "id"]

    def __str__(self):
        return self.title


class RubricQuestion(models.Model):
    """One question of a section (its foreign key ``review_block``), scored on a scale or by
    levels. ``description`` is the text a judge reads before scoring: written by an organizer and
    cleaned as mail bodies are (``core.richtext.sanitize_host_html``)."""

    client_key = models.CharField(max_length=64)
    title = models.CharField(max_length=300)
    description = models.TextField(blank=True, default="")
    scale_least = models.IntegerField(default=1)
    scale_most = models.IntegerField(default=6)
    required = models.BooleanField(default=True)
    #: Rubric levels, ranges of points: ``[{"points": ..., "to": ..., "description": ...}]``
    #: (``to`` is optional). ``None`` keeps the integer scale.
    levels = models.JSONField(null=True, blank=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        abstract = True
        ordering = ["order", "id"]

    def __str__(self):
        return self.title


class JudgeSheet(models.Model):
    """One judge's scores of one team: a draft until it is submitted, then final until an
    organizer reopens it. ``scores``: ``{question id: points}``; ``comments``, for organizers
    only: ``{section id: text, "overall": text}``. A declared conflict of interest keeps the
    sheet but stops it counting until an organizer clears it."""

    scores = models.JSONField(default=dict)
    comments = models.JSONField(default=dict, blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    #: Any reopen (an organizer's, or a team's newer hand-in).
    reopened_at = models.DateTimeField(null=True, blank=True)
    reopen_requested_at = models.DateTimeField(null=True, blank=True)
    conflict_declared_at = models.DateTimeField(null=True, blank=True)
    conflict_reason = models.TextField(blank=True, default="")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True

    def state(self, scored: int) -> str:
        """Where the judge stands, with ``scored`` of the questions they are asked scored."""
        if self.conflict_declared_at:
            return CONFLICT_DECLARED
        if self.submitted_at:
            return SUBMITTED
        if scored or any(str(text).strip() for text in self.comments.values()):
            return IN_PROGRESS
        return NOT_STARTED

    def reopen(self, *also_changed, now=None) -> None:
        """Hand a submitted sheet back to its judge with its scores and comments, and answer a
        pending ask to reopen. ``also_changed``: other fields the caller set, saved with it."""
        self.submitted_at = self.reopen_requested_at = None
        self.reopened_at = now or timezone.now()
        self.save(
            update_fields=[
                "submitted_at",
                "reopened_at",
                "reopen_requested_at",
                "updated_at",
                *also_changed,
            ]
        )

    def ask_reopen(self) -> None:
        self.reopen_requested_at = timezone.now()
        self.save(update_fields=["reopen_requested_at", "updated_at"])

    def declare_conflict(self, reason: str) -> None:
        """Nothing when a conflict is declared already: its first reason stays."""
        if not self.conflict_declared_at:
            self._set_conflict(timezone.now(), reason)

    def clear_conflict(self) -> None:
        self._set_conflict(None, "")

    def _set_conflict(self, declared_at, reason) -> None:
        self.conflict_declared_at, self.conflict_reason = declared_at, reason
        self.save(update_fields=["conflict_declared_at", "conflict_reason", "updated_at"])
