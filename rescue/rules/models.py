"""Rule sets: the editable scoring rules of a Rescue league, and their frozen versions.

``tournament`` NULL is the site library; otherwise the row is the tournament's own copy, which a
stage links to (:class:`RescueStageRules`). Runs keep the exact version they were scored with.
"""

import hashlib
import json

from django.db import IntegrityError, models, transaction
from django.db.models import Max, Q

from core.rule_graph.model import content_hash
from rescue.rules.layout import model as layout_model


def version_hash(definition, layout) -> str:
    """Hash of what makes a rule version: the graph, plus the score-affecting part of the layout in
    force (how inputs are entered, the rules of controls and the score rules). Rules with no stored layout, or one
    whose score-affecting part is the starter's, and no control that scores (a Maze graph) hash as
    their graph: that is the version rows written before layouts existed. A Line graph's starter has
    a score rule (Checkpoint reached, No), so it is a version of its own."""
    from rescue.rules.layout.starter import starter

    initial = layout_model.scoring_part(starter(definition))
    part = layout_model.scoring_part(layout) if layout else initial
    if not part["controls"] and not part.get("score_rules") and part == initial:
        return content_hash(definition)
    canonical = {
        "graph": content_hash(definition),
        "layout": part,
    }
    text = json.dumps(canonical, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


class RescueRuleSet(models.Model):
    class League(models.TextChoices):
        LINE = "line", "Rescue Line"
        MAZE = "maze", "Rescue Maze"
        SIMULATION = "simulation", "Rescue Simulation"

    class Kind(models.TextChoices):
        STANDARD = "standard", "Main competition"
        TECHNICAL_CHALLENGE = "technical_challenge", "Technical Challenge"
        SUPERTEAM = "superteam", "SuperTeam"

    tournament = models.ForeignKey(
        "core.Tournament",
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="rescue_rule_sets",
    )
    source = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL, related_name="copies"
    )
    league_type = models.CharField(max_length=12, choices=League.choices)
    kind = models.CharField(max_length=20, choices=Kind.choices, default=Kind.STANDARD)
    year = models.PositiveSmallIntegerField()
    name = models.CharField(max_length=120)
    variant = models.CharField(max_length=20, blank=True)
    notes = models.TextField(blank=True)
    definition = models.JSONField(default=dict)
    layout = models.JSONField(
        default=dict,
        db_default={},  # the release before this one creates rule sets without a layout
        blank=True,
        help_text="The judge-screen layout (how inputs are entered, controls); empty: generated from the rules.",
    )
    archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["league_type", "kind", "-year", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name"],
                condition=Q(archived=False, tournament__isnull=False),
                name="rescue_ruleset_tournament_name_uniq",
            ),
            models.UniqueConstraint(
                fields=["name"],
                condition=Q(archived=False, tournament__isnull=True),
                name="rescue_ruleset_library_name_uniq",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def is_library(self) -> bool:
        return self.tournament_id is None

    def effective_layout(self) -> dict:
        """The layout in force: the stored one, or the starter generated from the graph."""
        return layout_model.effective(self.definition, self.layout)

    def current_version(self):
        """The version holding today's definition, written on first use. Safe to call from
        several requests at once: the unique (rule_set, content_hash) decides, the loser re-reads."""
        digest = version_hash(self.definition, self.layout)
        version = self.versions.filter(content_hash=digest).first()
        if version:
            return version
        for _attempt in range(2):
            number = (self.versions.aggregate(m=Max("number"))["m"] or 0) + 1
            try:
                with transaction.atomic():
                    return self.versions.create(
                        number=number,
                        content_hash=digest,
                        definition=self.definition,
                        layout=self.effective_layout(),
                    )
            except IntegrityError:
                version = self.versions.filter(content_hash=digest).first()
                if version:
                    return version
        raise IntegrityError("Could not write the rule set version.")


class RescueRuleSetVersion(models.Model):
    """An immutable copy of a rule set's definition, as it was when a run was scored with it."""

    rule_set = models.ForeignKey(RescueRuleSet, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    content_hash = models.CharField(max_length=64)
    definition = models.JSONField()
    layout = models.JSONField(
        default=dict, db_default={}, blank=True
    )  # frozen with the graph; never empty once written
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["rule_set", "number"]
        constraints = [
            models.UniqueConstraint(fields=["rule_set", "number"], name="rescue_rsv_number_uniq"),
            models.UniqueConstraint(
                fields=["rule_set", "content_hash"], name="rescue_rsv_hash_uniq"
            ),
        ]

    def __str__(self):
        return f"{self.rule_set} v{self.number}"


class RescueStageRules(models.Model):
    """The rule set a Rescue run stage scores with, and the library label its Line tiles were loaded
    with (``tile_label``: the Map tab's label filter starts on it; the rules never pick a tile)."""

    stage = models.OneToOneField(
        "core.Stage", on_delete=models.CASCADE, related_name="rescue_rules"
    )
    rule_set = models.ForeignKey(
        RescueRuleSet, on_delete=models.RESTRICT, related_name="stage_links"
    )
    tile_label = models.CharField(max_length=120, blank=True, default="")

    def __str__(self):
        return f"{self.stage}: {self.rule_set}"
