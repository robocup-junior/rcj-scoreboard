"""Scoring graphs: how reviewers' scores, documents, interviews and ranking parts add up to a score.

``tournament`` NULL is the site library; otherwise the row is the tournament's own copy, which a
document, an interview or a league's Ranking page uses. Editing a copy never touches the library row
and the other way round; "Update from library" is the way back (``documents.graphs.library``).
"""

from django.db import models
from django.db.models import Q


class ScoringGraph(models.Model):
    class Kind(models.TextChoices):
        DOCUMENT = "document", "Document"
        INTERVIEW = "interview", "Interview"
        OVERALL = "overall", "Overall ranking"

    tournament = models.ForeignKey(
        "core.Tournament",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="scoring_graphs",
    )
    #: The library row a tournament copy was made from.
    source = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="copies"
    )
    kind = models.CharField(max_length=10, choices=Kind.choices)
    year = models.PositiveSmallIntegerField()
    name = models.CharField(max_length=120)
    notes = models.TextField(blank=True)
    #: The graph (``core.rule_graph``); its ``league`` key holds ``kind``.
    definition = models.JSONField(default=dict)
    archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["kind", "-year", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name"],
                condition=Q(archived=False, tournament__isnull=False),
                name="documents_scoringgraph_tournament_name_uniq",
            ),
            models.UniqueConstraint(
                fields=["name"],
                condition=Q(archived=False, tournament__isnull=True),
                name="documents_scoringgraph_library_name_uniq",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def is_library(self) -> bool:
        return self.tournament_id is None
