"""Robot inspection: league profile, robots, modules, daily records, photos."""

import logging

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import (
    MaxValueValidator,
    MinValueValidator,
    RegexValidator,
)
from django.db import models, transaction
from django.db.models.functions import Upper
from django.db.models.signals import post_delete
from django.dispatch import receiver

from core.models import League, Team, Tournament
from soccer.inspection import MAC_PATTERN, normalize_mac

logger = logging.getLogger(__name__)


class LeagueInspectionProfile(models.Model):
    """Per-league inspection config. Marks a soccer league inspectable.

    Resolves the fact that ``core.League`` has no machine-readable type:
    a Host picks the ``category`` (which selects the criteria template)
    and declares how many robots each team fields.
    """

    class Category(models.TextChoices):
        VISION = "vision", "Soccer Vision"
        INFRARED = "infrared", "Soccer Infrared"

    league = models.OneToOneField(
        League,
        on_delete=models.CASCADE,
        related_name="inspection_profile",
    )
    #: Hard domain cap: RCJ soccer is 2v2, so even with spares no league
    #: fields more robots than this. ensure_robots() inserts one row per
    #: team per number from an editor-facing GET, so an uncapped typo
    #: (e.g. 5000) would mass-insert rows mid-tournament.
    MAX_ROBOTS_PER_TEAM = 10

    category = models.CharField(max_length=16, choices=Category.choices)
    robots_per_team = models.PositiveSmallIntegerField(
        default=2,
        validators=[MinValueValidator(1), MaxValueValidator(MAX_ROBOTS_PER_TEAM)],
        help_text="Robots auto-created per team. Lowering never deletes.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(category__in=["vision", "infrared"]),
                name="soccer_inspectionprofile_category_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(robots_per_team__gte=1, robots_per_team__lte=10),
                name="soccer_inspectionprofile_robots_per_team_range",
            ),
        ]

    def __str__(self):
        return f"Inspection profile for {self.league.name}"


class Robot(models.Model):
    """A single robot fielded by a team. Auto-created from the league
    profile's ``robots_per_team`` (see soccer.inspection.ensure_robots)."""

    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="robots")
    number = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1)],
        help_text="1-based index within the team.",
    )
    name = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["team", "number"]
        constraints = [
            models.UniqueConstraint(
                fields=["team", "number"],
                name="soccer_robot_team_number_uniq",
            ),
            # PositiveSmallIntegerField only enforces >= 0; the whole
            # feature (URL bounds, fielded-robot queries) assumes 1-based
            # numbers, and admin is a supported write path.
            models.CheckConstraint(
                condition=models.Q(number__gte=1),
                name="soccer_robot_number_gte_1",
            ),
        ]

    def __str__(self):
        return f"{self.team.name} — robot {self.number}"


class Module(models.Model):
    """A hardware module (e.g. communication module) identified by MAC.

    Tournament-scoped: the same physical MAC may recur across tournaments.
    Assigned to at most one robot; a robot may hold several modules.
    """

    tournament = models.ForeignKey(
        Tournament,
        on_delete=models.CASCADE,
        related_name="inspection_modules",
    )
    mac_address = models.CharField(
        max_length=17,
        validators=[
            RegexValidator(
                MAC_PATTERN,
                "Enter a valid MAC address (e.g. A1:B2:C3:D4:E5:F6).",
            )
        ],
    )
    label = models.CharField(max_length=100, blank=True)
    module_type = models.CharField(max_length=32, default="comm")
    robot = models.ForeignKey(
        Robot,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="modules",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tournament", "mac_address"]
        constraints = [
            models.UniqueConstraint(
                "tournament",
                Upper("mac_address"),
                name="soccer_module_tournament_mac_ci_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.mac_address} ({self.module_type})"

    def save(self, *args, **kwargs):
        if self.mac_address:
            self.mac_address = normalize_mac(self.mac_address)
        # Django's save() skips validation; run the MAC field validators
        # and the cross-tournament invariant explicitly so neither can
        # persist via the programmatic path (fail loudly), not only
        # through forms/full_clean().
        self._meta.get_field("mac_address").run_validators(self.mac_address)
        self.clean()
        super().save(*args, **kwargs)

    def clean(self):
        # The registry view scopes the robot queryset to the tournament,
        # but admin and programmatic writes bypass that: a module listed
        # under tournament A must never point at tournament B's robot.
        if (
            self.robot is not None
            and self.tournament_id is not None
            and self.robot.team.league.tournament_id != self.tournament_id
        ):
            raise ValidationError(
                {"robot": "Robot belongs to a different tournament than this module."}
            )


class Inspection(models.Model):
    """One daily inspection record per robot (latest edit wins)."""

    class Result(models.TextChoices):
        PASS = "pass", "Pass"
        FAIL = "fail", "Fail"
        CONDITIONAL = "conditional", "Conditional"

    #: Results that count as "cleared" for the soft match-flag warning.
    OK_RESULTS = frozenset({Result.PASS, Result.CONDITIONAL})

    robot = models.ForeignKey(Robot, on_delete=models.CASCADE, related_name="inspections")
    inspection_date = models.DateField()
    result = models.CharField(max_length=12, choices=Result.choices)
    inspected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-inspection_date", "robot"]
        constraints = [
            models.UniqueConstraint(
                fields=["robot", "inspection_date"],
                name="soccer_inspection_robot_date_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(result__in=["pass", "fail", "conditional"]),
                name="soccer_inspection_result_valid",
            ),
        ]

    def __str__(self):
        return f"{self.robot} on {self.inspection_date}: {self.result}"


class InspectionMeasurement(models.Model):
    """One recorded value per inspection criterion (see inspection_criteria)."""

    inspection = models.ForeignKey(
        Inspection, on_delete=models.CASCADE, related_name="measurements"
    )
    criterion_key = models.CharField(max_length=40)
    value_number = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    value_bool = models.BooleanField(null=True, blank=True)
    passed = models.BooleanField(null=True, blank=True)

    class Meta:
        ordering = ["inspection", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["inspection", "criterion_key"],
                name="soccer_measurement_inspection_key_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.criterion_key} = {self.value_number or self.value_bool}"


def robot_photo_path(instance, filename):
    """media/robots/<tournament_id>/<team_id>/<filename>."""
    team = instance.robot.team
    return f"robots/{team.league.tournament_id}/{team.pk}/{filename}"


class RobotPhoto(models.Model):
    """A photo in a robot's gallery, optionally tagged to a day's inspection."""

    robot = models.ForeignKey(Robot, on_delete=models.CASCADE, related_name="photos")
    image = models.ImageField(upload_to=robot_photo_path)
    caption = models.CharField(max_length=200, blank=True)
    inspection = models.ForeignKey(
        Inspection,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="photos",
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["robot", "-created_at"]

    def __str__(self):
        return f"Photo of {self.robot}"

    def save(self, *args, **kwargs):
        # Django's save() skips validation; run the cross-robot invariant
        # explicitly so it cannot persist via the programmatic path (fail
        # loudly), not only through forms/full_clean(). Mirrors
        # Module.save().
        self.clean()
        super().save(*args, **kwargs)

    def clean(self):
        # The feature views always derive inspection from the photo's own
        # robot, but admin and programmatic writes bypass that: a photo
        # tagged to another robot's inspection renders on that robot's
        # read-only history page while the authorized image URL (scoped
        # to the photo's robot) 404s.
        if self.inspection is not None and self.inspection.robot_id != self.robot_id:
            raise ValidationError(
                {"inspection": "Inspection must belong to the same robot as the photo."}
            )


@receiver(post_delete, sender=RobotPhoto)
def _delete_robot_photo_file(sender, instance, **kwargs):
    """Remove the storage object when a RobotPhoto row is deleted.

    Django never deletes FieldFile storage objects on model deletion, and
    photos are deleted through more paths than the UI view: Django admin
    (the documented recovery path for surplus robots) and FK cascades from
    Robot/Team/Tournament all drop rows. One receiver covers every path so
    MEDIA_ROOT does not accumulate orphans.

    The storage delete is deferred to transaction.on_commit: post_delete
    fires inside any enclosing atomic block, and deleting the file
    immediately would leave a restored row pointing at a missing file if
    that transaction rolls back. Row-first ordering still holds — the
    callback runs only after the row deletion is durable. Storage errors
    in the callback are logged, not raised: an orphaned file is the
    benign failure mode, and raising from on_commit would mask the
    already-committed delete (and any later post_delete work, e.g. audit
    logging) with a spurious error.
    """
    if not instance.image:
        return
    storage, name = instance.image.storage, instance.image.name

    def _delete_file():
        try:
            storage.delete(name)
        except Exception:
            logger.warning("Failed to delete robot photo file %r from storage", name, exc_info=True)

    transaction.on_commit(_delete_file)
