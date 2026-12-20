"""A league's scoring graph: how its documents, interviews, run stages and typed-in scores add up
to the ranking score.

``tournament`` NULL is the site library, one row per graph, tagged with the catalog league it
belongs to (``league_kind``). Otherwise the row is a league's own copy (``RankingSettings``
points at it). Editing a copy never touches the library row and the other way round; "Update from
library" is the way back (``documents.graphs.library``).
"""

from django.db import models
from django.db.models import Q


class ScoringGraph(models.Model):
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
    #: The catalog league (``core.league_catalog`` key) the graph is for: the library graph a league
    #: starts from is the one with its kind.
    league_kind = models.CharField(max_length=40)
    year = models.PositiveSmallIntegerField()
    name = models.CharField(max_length=120)
    notes = models.TextField(blank=True)
    #: The graph (``core.rule_graph``); its ``league`` key is ``"ranking"``.
    definition = models.JSONField(default=dict)
    archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["league_kind", "-year", "name"]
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
