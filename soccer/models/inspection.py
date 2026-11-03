"""Robot inspection: league profile, robots, modules, daily records, photos."""

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator, RegexValidator
from django.db import models
from django.db.models.functions import Upper
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone

from core.models import League, Team, Tournament, tournament_tz
from core.storage import delete_storage_file_on_commit
from soccer.inspection import MAC_PATTERN, normalize_mac


class LeagueInspectionProfile(models.Model):
    """Per-league inspection config; the category set is derived from ``league_type``.

    Soccer keeps its Vision/Infrared split, Rescue and OnStage get one fixed
    single-robot profile each. League types without a category are not inspectable.
    """

    class Category(models.TextChoices):
        VISION = "vision", "Soccer Vision"
        INFRARED = "infrared", "Soccer Infrared"
        ENTRY_STANDARD_KIT = "entry_sk", "Soccer Entry Standard Kit"
        ENTRY_INFRARED = "entry_ir", "Soccer Entry Infrared"
        RESCUE = "rescue", "Rescue"
        ONSTAGE = "onstage", "OnStage"

    CATEGORY_CHOICES_BY_LEAGUE_TYPE = {
        League.Type.SOCCER: (
            Category.VISION,
            Category.INFRARED,
            Category.ENTRY_STANDARD_KIT,
            Category.ENTRY_INFRARED,
        ),
        League.Type.RESCUE: (Category.RESCUE,),
        League.Type.ONSTAGE: (Category.ONSTAGE,),
    }
    ROBOTS_PER_TEAM_BY_LEAGUE_TYPE = {
        League.Type.RESCUE: 1,
        League.Type.ONSTAGE: 1,
    }
    # The Entry leagues are 1v1: one robot per team.
    ROBOTS_PER_TEAM_BY_CATEGORY = {Category.ENTRY_STANDARD_KIT: 1, Category.ENTRY_INFRARED: 1}

    class Mode(models.TextChoices):
        ONCE = "once", "Once per event"
        DAILY = "daily", "Once a day"
        EVERY_GAME = "every_game", "Before every game"

    #: Rescue and OnStage have no matches to inspect before, so they get Once and Daily only.
    MODES_BY_LEAGUE_TYPE = {
        League.Type.SOCCER: (Mode.ONCE, Mode.DAILY, Mode.EVERY_GAME),
        League.Type.RESCUE: (Mode.ONCE, Mode.DAILY),
        League.Type.ONSTAGE: (Mode.ONCE, Mode.DAILY),
    }

    league = models.OneToOneField(
        League, on_delete=models.CASCADE, related_name="inspection_profile"
    )
    # New profiles check every game. Profiles that existed before #403 stay on once a day.
    mode = models.CharField(max_length=12, choices=Mode.choices, default=Mode.EVERY_GAME)
    # False only on profiles that predate every-game mode, until the host dismisses the offer.
    every_game_offer_dismissed = models.BooleanField(default=True)
    # mint_robots() inserts rows per team from a GET, so a typo here must not mass-insert.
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
                condition=models.Q(
                    category__in=[
                        "vision",
                        "infrared",
                        "entry_sk",
                        "entry_ir",
                        "rescue",
                        "onstage",
                    ]
                ),
                name="soccer_inspectionprofile_category_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(robots_per_team__gte=1, robots_per_team__lte=10),
                name="soccer_inspectionprofile_robots_per_team_range",
            ),
            models.CheckConstraint(
                condition=models.Q(mode__in=["once", "daily", "every_game"]),
                name="soccer_inspectionprofile_mode_valid",
            ),
        ]

    def __str__(self):
        return f"Inspection profile for {self.league.name}"

    def clean(self):
        if self.league_id is None:  # a form validates before the view sets the league
            return
        allowed = self.MODES_BY_LEAGUE_TYPE.get(self.league.league_type, ())
        if self.mode not in allowed:
            raise ValidationError(
                {"mode": "This inspection mode is not available for this league."}
            )

    @classmethod
    def default_mode_for_league_type(cls, league_type):
        """Before every game wherever it is offered (soccer), else once a day (#403)."""
        modes = cls.MODES_BY_LEAGUE_TYPE.get(league_type, ())
        return cls.Mode.EVERY_GAME if cls.Mode.EVERY_GAME in modes else cls.Mode.DAILY

    @classmethod
    def mode_choices_for_league_type(cls, league_type):
        modes = cls.MODES_BY_LEAGUE_TYPE.get(league_type, ())
        return [(mode.value, mode.label) for mode in modes]

    @classmethod
    def category_choices_for_league_type(cls, league_type):
        categories = cls.CATEGORY_CHOICES_BY_LEAGUE_TYPE.get(league_type, ())
        return [(category.value, category.label) for category in categories]

    @classmethod
    def default_category_for_league_type(cls, league_type):
        """The only category for single-choice league types, else ``None``."""
        categories = cls.CATEGORY_CHOICES_BY_LEAGUE_TYPE.get(league_type, ())
        return categories[0].value if len(categories) == 1 else None

    @classmethod
    def default_robots_per_team_for_league_type(cls, league_type):
        return cls.ROBOTS_PER_TEAM_BY_LEAGUE_TYPE.get(league_type)

    @classmethod
    def default_robots_per_team_for_category(cls, category):
        return cls.ROBOTS_PER_TEAM_BY_CATEGORY.get(category)


class InspectionCustomItem(models.Model):
    """A host-added line on the inspection checklist: a pass/fail check or a notice (#379).

    A *check* is one more yes/no criterion, recorded like the standard ones. A *notice* is
    information the inspector gives the team; it is never recorded and never blocks a Pass.
    ``league`` empty means every league of the tournament; ``category`` empty means every
    checklist category. Items are deactivated, not deleted, so recorded answers keep their label.
    """

    class Kind(models.TextChoices):
        CHECK = "check", "Check (pass/fail)"
        NOTICE = "notice", "Notice for the team"

    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="inspection_custom_items"
    )
    league = models.ForeignKey(
        League,
        null=True,
        blank=True,
        on_delete=models.CASCADE,
        related_name="inspection_custom_items",
        help_text="Empty: every league of the tournament.",
    )
    category = models.CharField(
        max_length=16,
        blank=True,
        choices=LeagueInspectionProfile.Category.choices,
        help_text="Empty: every checklist category.",
    )
    kind = models.CharField(max_length=8, choices=Kind.choices, default=Kind.CHECK)
    label = models.CharField(max_length=200)
    position = models.PositiveSmallIntegerField(default=0, help_text="Lower comes first.")
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["position", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(kind__in=["check", "notice"]),
                name="soccer_inspectioncustomitem_kind_valid",
            ),
        ]

    def __str__(self):
        return self.label

    def clean(self):
        if (
            self.league_id
            and self.tournament_id
            and self.league.tournament_id != self.tournament_id
        ):
            raise ValidationError({"league": "The league belongs to another tournament."})

    @property
    def key(self):
        """The ``criterion_key`` of its recorded answers (a check only)."""
        return f"custom_{self.pk}"

    @property
    def is_check(self):
        return self.kind == self.Kind.CHECK


class InspectionSwitchedOffItem(models.Model):
    """A standard (rulebook) checklist item a host switched off for one league (#379).

    The item stays listed as "switched off for this league", so inspectors know it is not
    checked. Switching it back on deletes the row; both changes are audited.
    """

    league = models.ForeignKey(
        League, on_delete=models.CASCADE, related_name="inspection_switched_off_items"
    )
    criterion_key = models.CharField(max_length=40)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["league", "criterion_key"],
                name="soccer_inspectionswitchedoff_league_key_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.criterion_key} switched off for {self.league_id}"


class Robot(models.Model):
    team = models.ForeignKey(Team, on_delete=models.CASCADE, related_name="robots")
    number = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(1)], help_text="1-based index within the team."
    )
    name = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["team", "number"]
        constraints = [
            models.UniqueConstraint(
                fields=["team", "number"], name="soccer_robot_team_number_uniq"
            ),
            models.CheckConstraint(
                condition=models.Q(number__gte=1), name="soccer_robot_number_gte_1"
            ),
        ]

    def __str__(self):
        return f"{self.team.name} — robot {self.number}"


class Module(models.Model):
    """A hardware module identified by MAC, tournament-scoped, held by at most one robot."""

    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="inspection_modules"
    )
    mac_address = models.CharField(
        max_length=17,
        validators=[
            RegexValidator(MAC_PATTERN, "Enter a valid MAC address (e.g. A1:B2:C3:D4:E5:F6).")
        ],
    )
    label = models.CharField(max_length=100, blank=True)
    module_type = models.CharField(max_length=32, default="comm")
    robot = models.ForeignKey(
        Robot, on_delete=models.SET_NULL, null=True, blank=True, related_name="modules"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["tournament", "mac_address"]
        constraints = [
            models.UniqueConstraint(
                "tournament", Upper("mac_address"), name="soccer_module_tournament_mac_ci_uniq"
            )
        ]

    def __str__(self):
        return f"{self.mac_address} ({self.module_type})"

    def save(self, *args, **kwargs):
        if self.mac_address:
            self.mac_address = normalize_mac(self.mac_address)
        # save() skips validation; fail loudly on programmatic writes too.
        self._meta.get_field("mac_address").run_validators(self.mac_address)
        self.clean()
        super().save(*args, **kwargs)

    def clean(self):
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

    OK_RESULTS = frozenset({Result.PASS, Result.CONDITIONAL})

    class ClearedHow(models.TextChoices):
        CONDITIONS_MET = "conditions_met", "All conditions met"
        COMMITTEE = "committee", "Cleared by the committee"

    robot = models.ForeignKey(Robot, on_delete=models.CASCADE, related_name="inspections")
    inspection_date = models.DateField()
    result = models.CharField(max_length=12, choices=Result.choices)
    # Before-every-game mode: the match this full inspection was done right before.
    for_match = models.ForeignKey(
        "soccer.Match",
        # A pre-game inspection belongs to its match and goes with it (each row is audit logged).
        # SET_NULL would turn two of one robot's games on a day into colliding plain records.
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="pregame_inspections",
    )
    inspected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    notes = models.TextField(blank=True)
    # An open Conditional blocks the robot until it is cleared (every condition met, or the
    # committee clears it) or a newer inspection of the robot replaces it.
    cleared_at = models.DateTimeField(null=True, blank=True)
    cleared_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    cleared_how = models.CharField(max_length=16, choices=ClearedHow.choices, blank=True)
    clear_note = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-inspection_date", "robot"]
        constraints = [
            # One record per robot and day, except the full inspections recorded for a match.
            models.UniqueConstraint(
                fields=["robot", "inspection_date"],
                condition=models.Q(for_match__isnull=True),
                name="soccer_inspection_robot_date_uniq",
            ),
            models.UniqueConstraint(
                fields=["robot", "for_match"],
                condition=models.Q(for_match__isnull=False),
                name="soccer_inspection_robot_match_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(result__in=["pass", "fail", "conditional"]),
                name="soccer_inspection_result_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(result="conditional")
                | models.Q(cleared_at__isnull=True, cleared_how="", clear_note=""),
                name="soccer_inspection_cleared_only_conditional",
            ),
        ]

    def __str__(self):
        return f"{self.robot} on {self.inspection_date}: {self.result}"

    def clean(self):
        if self.for_match_id is None:
            return
        from soccer.inspection_rules import pregame_match_error

        profile = getattr(self.robot.team.league, "inspection_profile", None)
        error = (
            pregame_match_error(self.robot, profile, self.for_match)
            if profile is not None
            else "This league has no inspection profile."
        )
        if error:
            raise ValidationError({"for_match": error})

    @property
    def is_open_conditional(self) -> bool:
        """A Conditional whose conditions are neither all met nor cleared by the committee."""
        return self.result == self.Result.CONDITIONAL and self.cleared_at is None


class InspectionCondition(models.Model):
    """One thing a Conditional robot must still fix, confirmed by the match's referee."""

    class Via(models.TextChoices):
        WEB = "web", "Match page"
        APP = "app", "Referee app"

    inspection = models.ForeignKey(Inspection, on_delete=models.CASCADE, related_name="conditions")
    text = models.CharField(max_length=200)
    position = models.PositiveSmallIntegerField(default=0)
    met_at = models.DateTimeField(null=True, blank=True)
    met_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    met_match = models.ForeignKey(
        "soccer.Match", on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    met_via = models.CharField(max_length=4, choices=Via.choices, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["inspection", "position", "id"]

    def __str__(self):
        return self.text

    @property
    def is_met(self) -> bool:
        return self.met_at is not None


class InspectionMeasurement(models.Model):
    inspection = models.ForeignKey(
        Inspection, on_delete=models.CASCADE, related_name="measurements"
    )
    criterion_key = models.CharField(max_length=40)
    value_number = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    value_bool = models.BooleanField(null=True, blank=True)
    # A CHOICE criterion's answer (e.g. the kicker: yes / no / none).
    value_choice = models.CharField(max_length=16, blank=True)
    passed = models.BooleanField(null=True, blank=True)
    # How a battery voltage was entered (cells, nominal or measured + tolerance), so an
    # edit shows the inspector's own inputs again. Empty for other criteria.
    inputs = models.JSONField(default=dict, blank=True)

    class Meta:
        ordering = ["inspection", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["inspection", "criterion_key"],
                name="soccer_measurement_inspection_key_uniq",
            )
        ]

    def __str__(self):
        value = self.value_number if self.value_number is not None else self.value_bool
        return f"{self.criterion_key} = {value}"


def robot_photo_path(instance, filename):
    team = instance.robot.team
    return f"robots/{team.league.tournament_id}/{team.pk}/{filename}"


def robot_photo_thumb_path(instance, filename):
    team = instance.robot.team
    return f"robots/{team.league.tournament_id}/{team.pk}/thumbs/{filename}"


class RobotPhoto(models.Model):
    SLOT_TOP = "top"
    SLOT_FRONT = "front"
    SLOT_BOTTOM = "bottom"
    SLOT_OTHER = "other"
    SLOT_CHOICES = [
        (SLOT_TOP, "Top"),
        (SLOT_FRONT, "Front"),
        (SLOT_BOTTOM, "Bottom"),
        (SLOT_OTHER, "Other"),
    ]
    #: Slots that hold one photo per robot per day; "other" holds any number.
    STANDARD_SLOTS = (SLOT_TOP, SLOT_FRONT, SLOT_BOTTOM)

    robot = models.ForeignKey(Robot, on_delete=models.CASCADE, related_name="photos")
    # The original upload, stored unchanged; ``thumbnail`` is what the pages display.
    image = models.ImageField(upload_to=robot_photo_path)
    thumbnail = models.ImageField(upload_to=robot_photo_thumb_path, blank=True)
    slot = models.CharField(max_length=8, choices=SLOT_CHOICES, default=SLOT_OTHER)
    # The tournament-local day the photo belongs to (defaults to today on first save).
    photo_date = models.DateField()
    caption = models.CharField(max_length=200, blank=True)
    inspection = models.ForeignKey(
        Inspection, on_delete=models.SET_NULL, null=True, blank=True, related_name="photos"
    )
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["robot", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["robot", "photo_date", "slot"],
                condition=~models.Q(slot="other"),
                name="soccer_robotphoto_slot_day_uniq",
            )
        ]

    def __str__(self):
        return f"Photo of {self.robot}"

    def save(self, *args, **kwargs):
        if self.photo_date is None:
            tournament = self.robot.team.league.tournament
            self.photo_date = timezone.now().astimezone(tournament_tz(tournament)).date()
        self.clean()
        super().save(*args, **kwargs)

    def clean(self):
        if self.inspection is not None and self.inspection.robot_id != self.robot_id:
            raise ValidationError(
                {"inspection": "Inspection must belong to the same robot as the photo."}
            )


@receiver(post_delete, sender=RobotPhoto)
def _delete_robot_photo_file(sender, instance, **kwargs):
    """Delete the storage object after the row delete commits (Django never does this itself)."""
    delete_storage_file_on_commit(instance.image, "robot photo file")
    delete_storage_file_on_commit(instance.thumbnail, "robot photo thumbnail")
