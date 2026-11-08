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
    """Per-league inspection config: how many robots a team has. A league has a profile exactly
    while it has an active ``InspectionPoint``; the points say when robots are inspected and
    against which checklist (``mode`` and ``category`` are read from them).

    Soccer keeps its Vision/Infrared split, Rescue and OnStage get one fixed single-robot
    profile each. League types without a category are not inspectable.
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
        """What the league's points add up to for the rules; derived, never stored."""

        ONCE = "once", "Once per tournament"
        DAILY = "daily", "Once a day"
        EVERY_GAME = "every_game", "Before every match"

    league = models.OneToOneField(
        League, on_delete=models.CASCADE, related_name="inspection_profile"
    )
    # mint_robots() inserts rows per team from a GET, so a typo here must not mass-insert.
    MAX_ROBOTS_PER_TEAM = 10

    robots_per_team = models.PositiveSmallIntegerField(
        default=2,
        validators=[MinValueValidator(1), MaxValueValidator(MAX_ROBOTS_PER_TEAM)],
        help_text="Robots auto-created per team. Lowering never deletes.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(robots_per_team__gte=1, robots_per_team__lte=10),
                name="soccer_inspectionprofile_robots_per_team_range",
            ),
        ]

    def __str__(self):
        return f"Inspection profile for {self.league.name}"

    _UNSET = object()
    _mode_override = _UNSET

    @property
    def mode(self):
        """How the league's inspection points add up for the rules: ``every_game`` when a
        point is "before each match", else ``daily`` when one is "every tournament day", else
        ``once``; ``None`` when no point is active (the league is not inspected).

        Reads the points on every access; ``match_clearances`` reads it once per call.
        """
        if self._mode_override is not self._UNSET:
            return self._mode_override
        moments = set(
            InspectionPoint.objects.filter(league_id=self.league_id, active=True).values_list(
                "moment", flat=True
            )
        )
        return self.mode_of_moments(moments)

    @mode.setter
    def mode(self, value):
        self._mode_override = value

    def get_mode_display(self):
        mode = self.mode
        return self.Mode(mode).label if mode else ""

    @classmethod
    def mode_of_moments(cls, moments):
        if InspectionPoint.Moment.BEFORE_EACH_MATCH in moments:
            return cls.Mode.EVERY_GAME
        if InspectionPoint.Moment.EACH_MORNING in moments:
            return cls.Mode.DAILY
        if moments:
            return cls.Mode.ONCE
        return None

    @property
    def category(self):
        """The rulebook category of the league's checklist: the first active point's checklist
        template, else the league catalog's, else the league type's only one; ``""`` if none."""
        template = (
            InspectionPoint.objects.filter(
                league_id=self.league_id, active=True, checklist__isnull=False
            )
            .exclude(checklist__template_key="")
            .order_by("order", "pk")
            .values_list("checklist__template_key", flat=True)
            .first()
        )
        if template:
            return template
        from core.league_catalog import catalog_entry_for

        entry = catalog_entry_for(self.league)
        if entry is not None and entry.inspection_category:
            return entry.inspection_category
        return self.default_category_for_league_type(self.league.league_type) or ""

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


class InspectionChecklist(models.Model):
    """An inspection checklist as data (INS-2): a named list of items a tournament inspects
    robots against. Seeded from the rulebook templates (``soccer.inspection_criteria``), then
    the host's own. Editing never touches recorded history: a recording reads the immutable
    ``InspectionChecklistVersion`` that matched the content when it was saved."""

    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="inspection_checklists"
    )
    name = models.CharField(max_length=100)
    league_type = models.CharField(max_length=16, choices=League.Type.choices)
    #: The rulebook template it was seeded from (a ``LeagueInspectionProfile.Category``), or "".
    template_key = models.CharField(
        max_length=16, blank=True, choices=LeagueInspectionProfile.Category.choices
    )
    #: Deleted from the lists; kept for the versions the records point at.
    archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["league_type", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name"],
                condition=models.Q(archived=False),
                name="soccer_inspectionchecklist_name_uniq",
            ),
        ]

    def __str__(self):
        return self.name

    def active_items(self):
        return [item for item in self.items.all() if item.active]

    def content(self) -> list[dict]:
        """The whole item list as it is now (what a version stores and the hash covers)."""
        return [item.as_dict() for item in self.items.all()]

    def content_hash(self) -> str:
        import hashlib
        import json

        blob = json.dumps(self.content(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode()).hexdigest()

    def current_version(self) -> InspectionChecklistVersion:
        """The version that matches the content now: a new one only when the content changed
        since the latest (created lazily, when an inspection is saved)."""
        digest = self.content_hash()
        latest = self.versions.order_by("-number").first()
        if latest is not None and latest.content_hash == digest:
            return latest
        return InspectionChecklistVersion.objects.create(
            checklist=self,
            number=(latest.number + 1) if latest else 1,
            items=self.content(),
            content_hash=digest,
        )


class InspectionChecklistItem(models.Model):
    """One line of a checklist. Seeded keys equal the ``criterion_key`` of today's recorded
    measurements, so existing records still match."""

    class Kind(models.TextChoices):
        NUMBER = "number", "Number"
        BOOL = "bool", "Yes / no"
        CHOICE = "choice", "Choice"
        BATTERY = "battery", "Battery voltage"
        NOTICE = "notice", "Notice for the team"

    checklist = models.ForeignKey(
        InspectionChecklist, on_delete=models.CASCADE, related_name="items"
    )
    key = models.SlugField(max_length=64, allow_unicode=False)
    label = models.CharField(max_length=200)
    kind = models.CharField(max_length=8, choices=Kind.choices)
    unit = models.CharField(max_length=16, blank=True)
    limit = models.FloatField(null=True, blank=True)
    expected = models.BooleanField(default=True)
    rule = models.CharField(max_length=200, blank=True)
    choices = models.JSONField(default=list, blank=True)
    passing = models.JSONField(default=list, blank=True)
    measured_allowance = models.CharField(max_length=16, default="full_charge")
    position = models.PositiveSmallIntegerField(default=0)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["position", "pk"]
        constraints = [
            models.UniqueConstraint(
                fields=["checklist", "key"], name="soccer_inspectionchecklistitem_key_uniq"
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=["number", "bool", "choice", "battery", "notice"]),
                name="soccer_inspectionchecklistitem_kind_valid",
            ),
        ]

    def __str__(self):
        return self.label

    def as_dict(self) -> dict:
        return {
            "key": self.key,
            "label": self.label,
            "kind": self.kind,
            "unit": self.unit,
            "limit": self.limit,
            "expected": self.expected,
            "rule": self.rule,
            "choices": self.choices,
            "passing": self.passing,
            "measured_allowance": self.measured_allowance,
            "position": self.position,
            "active": self.active,
        }

    def criterion(self):
        """This item as the ``Criterion`` the recording form and the evaluation use; ``None``
        for a notice (never recorded)."""
        from soccer.inspection_criteria import Criterion

        if self.kind not in (
            self.Kind.NUMBER,
            self.Kind.BOOL,
            self.Kind.BATTERY,
            self.Kind.CHOICE,
        ):
            return None
        return Criterion(
            key=self.key,
            label=self.label,
            kind=self.kind,
            unit=self.unit,
            limit=self.limit,
            expected=self.expected,
            rule=self.rule,
            measured_allowance=self.measured_allowance,
            choices=tuple(tuple(pair) for pair in self.choices),
            passing=frozenset(self.passing),
        )


class InspectionChecklistVersion(models.Model):
    """The checklist's content as it was when an inspection was saved. Immutable: it is written
    once, when the content differs from the latest version's, and never edited."""

    checklist = models.ForeignKey(
        InspectionChecklist, on_delete=models.CASCADE, related_name="versions"
    )
    number = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    items = models.JSONField()
    content_hash = models.CharField(max_length=64)

    class Meta:
        ordering = ["checklist", "number"]
        constraints = [
            models.UniqueConstraint(
                fields=["checklist", "number"], name="soccer_inspectionchecklistversion_number_uniq"
            ),
        ]

    def __str__(self):
        return f"{self.checklist} v{self.number}"

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("A checklist version is immutable; write a new one instead.")
        super().save(*args, **kwargs)

    def criteria(self, include=()):
        """The version's checks as ``Criterion`` objects, in order (notices left out). Items
        switched off in this version are left out unless their key is in ``include`` (a recorded
        answer still shows what was asked)."""
        from soccer.inspection_criteria import Criterion

        return [
            Criterion(
                key=row["key"],
                label=row["label"],
                kind=row["kind"],
                unit=row["unit"],
                limit=row["limit"],
                expected=row["expected"],
                rule=row["rule"],
                measured_allowance=row["measured_allowance"],
                choices=tuple(tuple(pair) for pair in row["choices"]),
                passing=frozenset(row["passing"]),
            )
            for row in self.items
            if (row["active"] or row["key"] in include)
            and row["kind"] in ("number", "bool", "battery", "choice")
        ]


class InspectionPoint(models.Model):
    """A moment at which a league's robots are inspected, and the checklist used then
    (INS-A a, INS-B a). The league's ``LeagueInspectionProfile.mode`` is read from its active
    points. Removing a point that has records switches it off (``active=False``) instead of
    deleting it, so the records keep their point."""

    class Moment(models.TextChoices):
        CHECK_IN = "check_in", "once"
        EACH_MORNING = "each_morning", "every tournament day"
        BEFORE_EACH_MATCH = "before_each_match", "before each match"

    league = models.ForeignKey(League, on_delete=models.CASCADE, related_name="inspection_points")
    name = models.CharField(max_length=100)
    moment = models.CharField(max_length=20, choices=Moment.choices)
    checklist = models.ForeignKey(
        "InspectionChecklist",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="points",
    )
    order = models.PositiveSmallIntegerField(default=0)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ["league", "order", "pk"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(moment__in=["check_in", "each_morning", "before_each_match"]),
                name="soccer_inspectionpoint_moment_valid",
            ),
            models.UniqueConstraint(
                fields=["league", "name"],
                condition=models.Q(active=True),
                name="soccer_inspectionpoint_name_uniq",
            ),
        ]

    def __str__(self):
        return self.name

    def clean(self):
        if (
            self.checklist_id
            and self.league_id
            and self.checklist.tournament_id != self.league.tournament_id
        ):
            raise ValidationError({"checklist": "The checklist belongs to another tournament."})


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
    label = models.CharField("Label / robot number", max_length=100, blank=True)
    robot = models.ForeignKey(
        Robot, on_delete=models.SET_NULL, null=True, blank=True, related_name="modules"
    )
    team = models.ForeignKey(
        Team, on_delete=models.SET_NULL, null=True, blank=True, related_name="modules"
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
        return f"{self.mac_address} ({self.label})" if self.label else self.mac_address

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
        if (
            self.team is not None
            and self.tournament_id is not None
            and self.team.league.tournament_id != self.tournament_id
        ):
            raise ValidationError(
                {"team": "Team belongs to a different tournament than this module."}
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
    # The inspection point it was recorded at. Nothing sets it until the desk records against
    # points; a deleted point leaves the record in place.
    point = models.ForeignKey(
        InspectionPoint, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    # The checklist as it was when recorded (INS-3 a): a later edit never changes this record.
    checklist_version = models.ForeignKey(
        InspectionChecklistVersion,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="inspections",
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
    def met_text(self) -> str:
        """ "met by <name> via <web|app> at match <label>" (parts left out when not stored)."""
        text = "met"
        if self.met_by_id:
            text += f" by {self.met_by.get_full_name() or self.met_by.email}"
        if self.met_via:
            text += f" via {self.met_via}"
        if self.met_match_id:
            text += f" at match {self.met_match.label}"
        return text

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
        if self.value_number is not None:
            value = self.value_number
        elif self.value_bool is not None:
            value = self.value_bool
        else:
            value = self.value_choice or None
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
