"""Rule sets: the editable scoring rules of a Rescue league, and their frozen versions.

``tournament`` NULL is the site library; otherwise the row is the tournament's own copy, which a
stage links to (:class:`RescueStageRules`). Runs keep the exact version they were scored with.
"""

from django.db import IntegrityError, models, transaction
from django.db.models import Max, Q

from core.rule_graph.model import content_hash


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
    # Unread: how a judge enters an input follows from the graph (``rescue.rules.layout.model``).
    layout = models.JSONField(
        default=dict,
        db_default={},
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
    def kind_label(self) -> str:
        return "Competition" if self.kind == self.Kind.STANDARD else self.get_kind_display()

    @property
    def is_library(self) -> bool:
        return self.tournament_id is None

    def current_version(self):
        """The version holding today's definition, written on first use. Safe to call from
        several requests at once: the unique (rule_set, content_hash) decides, the loser re-reads."""
        digest = content_hash(self.definition)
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
    layout = models.JSONField(default=dict, db_default={}, blank=True)  # unread too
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
