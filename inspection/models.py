"""Robot inspection shared by every sport: league setup, checklists, points, robots, records,
photos. Sports plug in through ``inspection.sports`` (occasions = matches / runs)."""

import hashlib
import json

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils import timezone

from core.audit import audit_register
from core.models import League, Team, Tournament, tournament_tz
from core.storage import delete_storage_file_on_commit


class LeagueInspection(models.Model):
    """Per-league inspection config: how many robots a team has and what happens when a robot
    is not cleared. A league has a row exactly while it has an active ``InspectionPoint``; the
    points say when robots are inspected and against which checklist (``mode`` and
    ``category`` are read from them).

    Soccer keeps its Vision/Infrared split, Rescue and OnStage get one fixed single-robot
    setup each. League types without a category are not inspectable.
    """

    class Category(models.TextChoices):
        VISION = "vision", "Soccer Vision"
        INFRARED = "infrared", "Soccer Infrared"
        ENTRY_STANDARD_KIT = "entry_sk", "Soccer Entry Standard Kit"
        ENTRY_INFRARED = "entry_ir", "Soccer Entry Infrared"
        RESCUE_LINE = "rescue_line", "Rescue Line"
        RESCUE_MAZE = "rescue_maze", "Rescue Maze"
        RESCUE_SIMULATION = "rescue_simulation", "Rescue Simulation"
        ONSTAGE = "onstage", "OnStage"

    CATEGORY_CHOICES_BY_LEAGUE_TYPE = {
        League.Type.SOCCER: (
            Category.VISION,
            Category.INFRARED,
            Category.ENTRY_STANDARD_KIT,
            Category.ENTRY_INFRARED,
        ),
        League.Type.RESCUE: (
            Category.RESCUE_LINE,
            Category.RESCUE_MAZE,
            Category.RESCUE_SIMULATION,
        ),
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

    class OnMissing(models.TextChoices):
        """What a robot without its inspection means at an occasion."""

        BLOCK = "block", "Block"
        WARN = "warn", "Warn"
        IGNORE = "ignore", "Ignore"

    league = models.OneToOneField(League, on_delete=models.CASCADE, related_name="inspection_setup")
    # mint_robots() inserts rows per team from a GET, so a typo here must not mass-insert.
    MAX_ROBOTS_PER_TEAM = 10

    robots_per_team = models.PositiveSmallIntegerField(
        default=2,
        validators=[MinValueValidator(1), MaxValueValidator(MAX_ROBOTS_PER_TEAM)],
        help_text="Robots auto-created per team. Lowering never deletes.",
    )
    on_missing = models.CharField(max_length=8, choices=OnMissing.choices, default=OnMissing.BLOCK)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(robots_per_team__gte=1, robots_per_team__lte=10),
                name="inspection_leagueinspection_robots_per_team_range",
            ),
            models.CheckConstraint(
                condition=models.Q(on_missing__in=["block", "warn", "ignore"]),
                name="inspection_leagueinspection_on_missing_valid",
            ),
        ]

    def __str__(self):
        return f"Inspection setup for {self.league.name}"

    _UNSET = object()
    _mode_override = _UNSET

    @property
    def mode(self):
        """How the league's inspection points add up for the rules: ``every_game`` when a
        point is "before each match", else ``daily`` when one is "every tournament day", else
        ``once``; ``None`` when no point is active (the league is not inspected).

        Reads the points on every access; the rules read it once per call.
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
        if InspectionPoint.Moment.BEFORE_EACH in moments:
            return cls.Mode.EVERY_GAME
        if InspectionPoint.Moment.DAILY in moments:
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


class ChecklistTemplate(models.Model):
    """An inspection checklist as data: a named list of items robots are inspected against.

    ``tournament`` NULL is the site library; set, it is the tournament's own copy (``source``
    points at the library row it was copied from). Seeded from the rulebook templates
    (``inspection.criteria``), then the host's own. Editing never touches recorded history: a
    recording reads the immutable ``ChecklistVersion`` that matched the content when it was
    saved."""

    tournament = models.ForeignKey(
        Tournament,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="inspection_checklists",
    )
    source = models.ForeignKey(
        "self", on_delete=models.SET_NULL, null=True, blank=True, related_name="copies"
    )
    name = models.CharField(max_length=100)
    sport = models.CharField(max_length=16, choices=League.Type.choices)
    #: The rulebook template it was seeded from (a ``LeagueInspection.Category``), or "".
    template_key = models.CharField(
        max_length=32, blank=True, choices=LeagueInspection.Category.choices
    )
    #: Whether inspectors photograph the team.
    team_photo = models.BooleanField(default=False)
    #: The robot photo slots, in order: ``[{"key", "label", "required"}]``. The key is stable
    #: (photos point at it), the label is the user's. "Other photos" is always there besides.
    photo_slots = models.JSONField(default=list, blank=True)
    #: Deleted from the lists; kept for the versions the records point at.
    archived = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["sport", "name"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name"],
                condition=models.Q(archived=False),
                name="inspection_checklisttemplate_name_uniq",
            ),
            models.UniqueConstraint(
                fields=["sport", "name"],
                condition=models.Q(archived=False, tournament__isnull=True),
                name="inspection_checklisttemplate_library_name_uniq",
            ),
        ]

    def __str__(self):
        return self.name

    def active_items(self):
        return [item for item in self.items.all() if item.active]

    def content(self) -> list[dict]:
        """The whole item list as it is now."""
        return [item.as_dict() for item in self.items.all()]

    def content_hash(self) -> str:
        """Hash of what a version stores: the items, the photo slots and the team photo."""
        blob = json.dumps(
            {
                "items": self.content(),
                "photo_slots": self.photo_slots,
                "team_photo": self.team_photo,
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(blob.encode()).hexdigest()

    def current_version(self) -> ChecklistVersion:
        """The version that matches the content now: a new one only when the content changed
        since the latest (created lazily, when an inspection is saved)."""
        digest = self.content_hash()
        latest = self.versions.order_by("-number").first()
        if latest is not None and latest.content_hash == digest:
            return latest
        return ChecklistVersion.objects.create(
            checklist=self,
            number=(latest.number + 1) if latest else 1,
            items=self.content(),
            photo_slots=self.photo_slots,
            team_photo=self.team_photo,
            content_hash=digest,
        )


class ChecklistItem(models.Model):
    """One line of a checklist. Seeded keys equal the ``criterion_key`` of recorded results, so
    existing records still match."""

    class Kind(models.TextChoices):
        NUMBER = "number", "Number"
        BOOL = "bool", "Yes / no"
        CHOICE = "choice", "Choice"
        BATTERY = "battery", "Battery voltage"
        NOTICE = "notice", "Notice for the team"

    checklist = models.ForeignKey(ChecklistTemplate, on_delete=models.CASCADE, related_name="items")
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
                fields=["checklist", "key"], name="inspection_checklistitem_key_uniq"
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=["number", "bool", "choice", "battery", "notice"]),
                name="inspection_checklistitem_kind_valid",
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
        from inspection.criteria import Criterion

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


class ChecklistVersion(models.Model):
    """The checklist's content as it was when an inspection was saved: its items and its photo
    slots. Immutable: it is written once, when the content differs from the latest version's,
    and never edited."""

    checklist = models.ForeignKey(
        ChecklistTemplate, on_delete=models.CASCADE, related_name="versions"
    )
    number = models.PositiveIntegerField()
    created_at = models.DateTimeField(auto_now_add=True)
    items = models.JSONField()
    #: The robot photo slots then: ``[{"key", "label", "required"}]`` in order.
    photo_slots = models.JSONField(default=list, blank=True)
    team_photo = models.BooleanField(default=False)
    content_hash = models.CharField(max_length=64)

    class Meta:
        ordering = ["checklist", "number"]
        constraints = [
            models.UniqueConstraint(
                fields=["checklist", "number"], name="inspection_checklistversion_number_uniq"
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
        from inspection.criteria import Criterion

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
    """A moment at which a league's robots are inspected, and the checklist used then.
    The league's ``LeagueInspection.mode`` is read from its active points. Removing a point
    that has records switches it off (``active=False``) instead of deleting it, so the records
    keep their point."""

    class Moment(models.TextChoices):
        ONCE = "once", "once"
        DAILY = "daily", "every tournament day"
        BEFORE_EACH = "before_each", "before each match"

    league = models.ForeignKey(League, on_delete=models.CASCADE, related_name="inspection_points")
    name = models.CharField(max_length=100)
    moment = models.CharField(max_length=12, choices=Moment.choices)
    checklist = models.ForeignKey(
        ChecklistTemplate,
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
                condition=models.Q(moment__in=["once", "daily", "before_each"]),
                name="inspection_inspectionpoint_moment_valid",
            ),
            models.UniqueConstraint(
                fields=["league", "name"],
                condition=models.Q(active=True),
                name="inspection_inspectionpoint_name_uniq",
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
                fields=["team", "number"], name="inspection_robot_team_number_uniq"
            ),
            models.CheckConstraint(
                condition=models.Q(number__gte=1), name="inspection_robot_number_gte_1"
            ),
        ]

    def __str__(self):
        return f"{self.team.name} — robot {self.number}"


class Inspection(models.Model):
    """One recorded inspection of a robot (latest edit of a day wins)."""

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
    # Before-every-game mode: the occasion (``match:12``) this full inspection was done right
    # before; the sport that owns the occasion deletes it with the occasion.
    occasion = models.CharField(max_length=40, blank=True)
    inspected_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    # The inspection point it was recorded at; a deleted point leaves the record in place.
    point = models.ForeignKey(
        InspectionPoint, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    # The checklist as it was when recorded: a later edit never changes this record.
    checklist_version = models.ForeignKey(
        ChecklistVersion,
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
            # One record per robot and day, except the full inspections recorded for an occasion.
            models.UniqueConstraint(
                fields=["robot", "inspection_date"],
                condition=models.Q(occasion=""),
                name="inspection_inspection_robot_date_uniq",
            ),
            models.UniqueConstraint(
                fields=["robot", "occasion"],
                condition=~models.Q(occasion=""),
                name="inspection_inspection_robot_occasion_uniq",
            ),
            models.CheckConstraint(
                condition=models.Q(result__in=["pass", "fail", "conditional"]),
                name="inspection_inspection_result_valid",
            ),
            models.CheckConstraint(
                condition=models.Q(result="conditional")
                | models.Q(cleared_at__isnull=True, cleared_how="", clear_note=""),
                name="inspection_inspection_cleared_only_conditional",
            ),
        ]

    def __str__(self):
        # No result in the name: Activity shows it beside the audit entries of the record's
        # rows and measures it when the page is drawn, so it would label an earlier
        # inspection's rows with the result of the one that replaced it.
        return f"{self.robot} on {self.inspection_date}"

    def clean(self):
        if not self.occasion:
            return
        from inspection.sports import occasion_error

        setup = getattr(self.robot.team.league, "inspection_setup", None)
        error = (
            occasion_error(self.robot, setup, self.occasion)
            if setup is not None
            else "This league has no inspection setup."
        )
        if error:
            raise ValidationError({"occasion": error})

    @property
    def is_open_conditional(self) -> bool:
        """A Conditional whose conditions are neither all met nor cleared by the committee."""
        return self.result == self.Result.CONDITIONAL and self.cleared_at is None


class InspectionCondition(models.Model):
    """One thing a Conditional robot must still fix, confirmed at the next occasion."""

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
    met_occasion = models.CharField(max_length=40, blank=True)
    met_via = models.CharField(max_length=4, choices=Via.choices, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["inspection", "position", "id"]

    def __str__(self):
        return self.text

    @property
    def met_text(self) -> str:
        """ "met by <name> via <web|app> at <occasion label>" (parts left out when not stored)."""
        text = "met"
        if self.met_by_id:
            text += f" by {self.met_by.get_full_name() or self.met_by.email}"
        if self.met_via:
            text += f" via {self.met_via}"
        if self.met_occasion:
            from inspection.sports import occasion_label

            league = self.inspection.robot.team.league
            label = occasion_label(league.league_type, self.met_occasion)
            if label:
                text += f" at {label}"
        return text

    @property
    def is_met(self) -> bool:
        return self.met_at is not None


class InspectionResult(models.Model):
    """One row per checklist item of an inspection: pass / fail or the measured value."""

    inspection = models.ForeignKey(Inspection, on_delete=models.CASCADE, related_name="results")
    criterion_key = models.CharField(max_length=64)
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
                name="inspection_result_inspection_key_uniq",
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


def _photo_team(instance):
    return instance.robot.team if instance.robot_id else instance.team


def photo_path(instance, filename):
    team = _photo_team(instance)
    return f"robots/{team.league.tournament_id}/{team.pk}/{filename}"


def photo_thumb_path(instance, filename):
    team = _photo_team(instance)
    return f"robots/{team.league.tournament_id}/{team.pk}/thumbs/{filename}"


class Photo(models.Model):
    """A photo of a robot or, with ``team`` set instead, of the team (exactly one is set).

    ``slot`` is the key of a photo slot of the checklist (``inspection.photo_slots``) the photo
    belongs to, or ``other``: the free extra photos of a robot. A new photo adds; the newest of
    a slot is the one shown."""

    SLOT_OTHER = "other"

    robot = models.ForeignKey(
        Robot, on_delete=models.CASCADE, null=True, blank=True, related_name="photos"
    )
    team = models.ForeignKey(
        Team, on_delete=models.CASCADE, null=True, blank=True, related_name="inspection_photos"
    )
    # Filled from the owner on save: the audit trail's one path to the tournament, robot or team.
    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="+", editable=False
    )
    # The original upload, stored unchanged; ``thumbnail`` is what the pages display.
    image = models.ImageField(upload_to=photo_path)
    thumbnail = models.ImageField(upload_to=photo_thumb_path, blank=True)
    slot = models.CharField(max_length=64, default=SLOT_OTHER)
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
        ordering = ["robot", "team", "-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(robot__isnull=False, team__isnull=True)
                    | models.Q(robot__isnull=True, team__isnull=False)
                ),
                name="inspection_photo_robot_xor_team",
            ),
        ]

    def __str__(self):
        return f"Photo of {self.robot or self.team}"

    def save(self, *args, **kwargs):
        self.check_owner()
        tournament = _photo_team(self).league.tournament
        self.tournament = tournament
        if self.photo_date is None:
            self.photo_date = timezone.now().astimezone(tournament_tz(tournament)).date()
        self.clean()
        super().save(*args, **kwargs)

    def check_owner(self):
        """Exactly one of robot / team. Not in ``clean()``: a form fills the owner after it."""
        if (self.robot_id is None) == (self.team_id is None):
            raise ValidationError("A photo is of a robot or of a team, not both or neither.")

    def clean(self):
        if self.inspection is not None and self.inspection.robot_id != self.robot_id:
            raise ValidationError(
                {"inspection": "Inspection must belong to the same robot as the photo."}
            )


@receiver(post_delete, sender=Photo)
def _delete_photo_file(sender, instance, **kwargs):
    """Delete the storage object after the row delete commits (Django never does this itself)."""
    delete_storage_file_on_commit(instance.image, "inspection photo file")
    delete_storage_file_on_commit(instance.thumbnail, "inspection photo thumbnail")


for _model, _path, _unscoped in (
    (LeagueInspection, "league__tournament", False),
    (Robot, "team__league__tournament", False),
    # NULL tournament: the site library, which is not audited (as the document type library).
    (ChecklistTemplate, "tournament", True),
    (ChecklistItem, "checklist__tournament", True),
    (ChecklistVersion, "checklist__tournament", True),
    (InspectionPoint, "league__tournament", False),
    (Inspection, "robot__team__league__tournament", False),
    (InspectionResult, "inspection__robot__team__league__tournament", False),
    (InspectionCondition, "inspection__robot__team__league__tournament", False),
    (Photo, "tournament", False),
):
    audit_register(_model, tournament=_path, unscoped_rows=_unscoped)
