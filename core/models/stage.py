"""Stages, their entries and Swiss rounds, and hand-set place and qualify overrides."""

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models
from django.utils.translation import gettext, pgettext_lazy

from core.models.league import League
from core.models.team import Team


class Stage(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", pgettext_lazy("stage status", "Draft")
        OPEN = "open", pgettext_lazy("stage status", "Open")
        COMPLETE = "complete", pgettext_lazy("stage status", "Complete")

    league = models.ForeignKey(League, on_delete=models.CASCADE, related_name="stages")
    name = models.CharField(max_length=100)
    order = models.PositiveIntegerField()
    league_app = models.CharField(
        max_length=32,
        help_text="Which per-league app owns this stage's config (e.g. 'soccer').",  # not translated
    )
    stage_type = models.CharField(
        max_length=32,
        help_text="Interpreted by league_app. Soccer: round_robin | swiss | single_elim.",  # not translated
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["league", "order"]
        constraints = [
            models.UniqueConstraint(
                fields=["league", "order"], name="core_stage_league_order_uniq"
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["draft", "open", "complete"]),
                name="core_stage_status_valid",
            ),
        ]
        indexes = [
            models.Index(fields=["league_app", "stage_type"], name="core_stage_app_type_idx")
        ]

    def __str__(self):
        return f"{self.name} ({self.league.name})"


class StageEntry(models.Model):
    """Frozen stage participation: the source of truth for standings and fixtures."""

    class Status(models.TextChoices):
        ACTIVE = "active", pgettext_lazy("team in a stage", "Active")
        WITHDRAWN = "withdrawn", pgettext_lazy("team in a stage", "Withdrawn")
        ADVANCED = "advanced", pgettext_lazy("team in a stage", "Advanced")
        ELIMINATED = "eliminated", pgettext_lazy("team in a stage", "Eliminated")

    stage = models.ForeignKey(Stage, on_delete=models.CASCADE, related_name="entries")
    team = models.ForeignKey(Team, on_delete=models.PROTECT, related_name="stage_entries")
    group = models.PositiveIntegerField(null=True, blank=True)
    seed = models.PositiveIntegerField(null=True, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.ACTIVE)
    entered_at = models.DateTimeField(auto_now_add=True)
    frozen_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["stage", "group", "seed", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["stage", "team"], name="core_stageentry_stage_team_uniq"
            ),
            models.CheckConstraint(
                condition=models.Q(status__in=["active", "withdrawn", "advanced", "eliminated"]),
                name="core_stageentry_status_valid",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(frozen_at__isnull=True)
                    | models.Q(frozen_at__gte=models.F("entered_at"))
                ),
                name="core_stageentry_frozen_gte_entered",
            ),
        ]
        indexes = [models.Index(fields=["stage", "group"], name="core_stageentry_group_idx")]

    def __str__(self):
        return f"{self.team} @ {self.stage} ({self.get_status_display()})"

    def clean(self):
        super().clean()
        # Descriptors (not ``_id``) so the check also fires for unsaved related objects.
        try:
            stage, team = self.stage, self.team
        except Stage.DoesNotExist, Team.DoesNotExist:
            return
        if stage is not None and team is not None and stage.league_id != team.league_id:
            raise ValidationError({"team": gettext("Team's league must match the stage's league.")})


class StageRound(models.Model):
    """One round of a Swiss stage; created by the fixture generator and the league plan.

    Round 1 is generated with the later rounds as pairing-pending placeholders
    (``paired_at`` empty); pairing a round fills them in and stamps ``paired_at``.
    """

    stage = models.ForeignKey(Stage, on_delete=models.CASCADE, related_name="stage_rounds")
    index = models.PositiveIntegerField(help_text="1-based round index within the stage.")
    created_at = models.DateTimeField(auto_now_add=True)
    # No default: whoever creates a round says whether it is paired (a round created with its
    # matches is, so it gets ``timezone.now()``) or only planned ahead (``None``).
    paired_at = models.DateTimeField(
        null=True,
        blank=True,
        help_text="When the teams of this round were paired; empty while it is only planned.",  # not translated
    )

    class Meta:
        ordering = ["stage", "index"]
        constraints = [
            models.UniqueConstraint(
                fields=["stage", "index"], name="core_stageround_stage_index_uniq"
            ),
            models.CheckConstraint(
                condition=models.Q(index__gte=1), name="core_stageround_index_positive"
            ),
        ]

    def __str__(self):
        return f"{self.stage} round {self.index}"


class PlaceOverride(models.Model):
    """An organizer's hand-set place for a team in a stage's table (override of a computed
    outcome, 2026-11-05): the standings position or, for a knockout, the final-ranking place.

    The computed ranking is never changed; this row only changes what is *shown*, next to an
    "overridden" mark. A reason is required; deleting the row is "Reset to computed". Both are
    audit-logged (the reason is in the entry).
    """

    stage = models.ForeignKey(Stage, on_delete=models.CASCADE, related_name="place_overrides")
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="place_overrides")
    place = models.PositiveIntegerField(validators=[MinValueValidator(1)])
    reason = models.CharField(max_length=200)
    set_by = models.ForeignKey(
        "core.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    set_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["stage", "team"], name="core_placeoverride_stage_team")
        ]

    def __str__(self):
        return f"PlaceOverride({self.stage_id}, {self.team_id}, {self.place})"  # not translated


class QualifyOverride(models.Model):
    """An organizer's hand-set qualified / not qualified mark for a team against the computed cut
    of a stage (override of a computed outcome, 2026-11-05). The computed cut is never changed;
    this shows next to the "overridden" mark and Advance's pre-ticked picks follow it. Same
    reason, audit and reset rules as ``PlaceOverride``."""

    stage = models.ForeignKey(Stage, on_delete=models.CASCADE, related_name="qualify_overrides")
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="qualify_overrides")
    qualifies = models.BooleanField()
    reason = models.CharField(max_length=200)
    set_by = models.ForeignKey(
        "core.User", null=True, blank=True, on_delete=models.SET_NULL, related_name="+"
    )
    set_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["stage", "team"], name="core_qualifyoverride_stage_team"
            )
        ]

    def __str__(self):
        return (
            f"QualifyOverride({self.stage_id}, {self.team_id}, {self.qualifies})"  # not translated
        )
