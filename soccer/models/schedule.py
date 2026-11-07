"""Field availability windows and per-tournament scheduling defaults."""

import datetime

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver

from core.models import Tournament


class FieldAvailability(models.Model):
    """Naive times on ``date``, interpreted in the tournament's timezone; several per day allowed."""

    field = models.ForeignKey("core.Field", on_delete=models.CASCADE, related_name="availability")
    date = models.DateField()
    starts_at = models.TimeField()
    ends_at = models.TimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = "field hours"
        ordering = ["field", "date", "starts_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="soccer_fieldavailability_ends_after_start",
            )
        ]
        indexes = [models.Index(fields=["field", "date"], name="soccer_fieldavail_field_date")]

    def __str__(self):
        return f"{self.field} {self.date} {self.starts_at}-{self.ends_at}"


class FieldHoursDay(models.Model):
    """The mark "this table's hours on this day are decided": only its stored windows count.

    Without a mark (and without windows) a day follows the live default of ``core.hours``: the
    union of the daily hours of the leagues that may use the table. With the mark and no
    windows the table is closed that day.
    """

    field = models.ForeignKey("core.Field", on_delete=models.CASCADE, related_name="hours_days")
    date = models.DateField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["field", "date"]
        constraints = [
            models.UniqueConstraint(fields=["field", "date"], name="soccer_fieldhoursday_uniq")
        ]

    def __str__(self):
        return f"{self.field} {self.date} (hours decided)"


class ScheduleTemplate(models.Model):
    """Per-tournament scheduling defaults, auto-created with the Tournament."""

    tournament = models.OneToOneField(
        Tournament, on_delete=models.CASCADE, related_name="schedule_template"
    )
    # The slot: what one match reserves on its field, period, half-time and buffer included.
    default_match_duration = models.DurationField(
        default=datetime.timedelta(minutes=40),
        validators=[MinValueValidator(datetime.timedelta(seconds=1))],
    )
    default_period_duration = models.DurationField(
        default=datetime.timedelta(minutes=10),
        validators=[MinValueValidator(datetime.timedelta(seconds=1))],
    )
    default_half_time_duration = models.DurationField(
        default=datetime.timedelta(minutes=5), validators=[MinValueValidator(datetime.timedelta(0))]
    )
    grid_anchor = models.TimeField(
        null=True,
        blank=True,
        verbose_name="Grid start",
        help_text=(
            "The first slot of each playing day starts here, in every league that has no start "
            "of its own. Blank: the earliest opening of a field the league can use that day."
        ),
    )
    referees_per_match = models.PositiveSmallIntegerField(
        default=1,
        validators=[MaxValueValidator(5)],
        verbose_name="Minimum referees per match",
        help_text="Referees schedule automatically assigns to each match (0-5). Zero allows scheduling without referees.",
    )
    rest_threshold_minutes = models.PositiveSmallIntegerField(
        default=30,
        validators=[MaxValueValidator(240)],
        verbose_name="Rest between a team's matches (minutes)",
        help_text=(
            "Warn when a team would play two matches less than this many minutes apart. "
            "Schedule automatically keeps teams this far apart. A warning never refuses anything: you "
            'confirm it with "anyway". 0 turns the warning off.'
        ),
    )
    short_notice_minutes = models.PositiveSmallIntegerField(
        default=60,
        validators=[MaxValueValidator(1440)],
        verbose_name="Short-notice warning (minutes)",
        help_text=(
            "Warn when an item is created, moved or published to start within this many "
            "minutes from now. A change to something that starts this soon is also sent to "
            "the teams at once instead of waiting for the batching window. 0 turns it off."
        ),
    )
    transition_minutes = models.PositiveSmallIntegerField(
        default=15,
        validators=[MaxValueValidator(240)],
        verbose_name="Transition between a team's other items (minutes)",
        help_text=(
            "Warn when a team's non-match items (a briefing, an interview, a shift) leave "
            "less than this many minutes between them. 0 turns the warning off."
        ),
    )
    referees_per_match_max = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MaxValueValidator(5)],
        verbose_name="Maximum referees per match",
        help_text=(
            "The referee planner never gives a match more than this many (at most 5). "
            "Blank: one more than the minimum."
        ),
    )
    # Which conflicts of interest between a referee and a team are enforced (#382, #393):
    # auto-place never places such a pair, and a manual assignment asks for a confirmation.
    conflict_rule_recorded = models.BooleanField(
        default=True,
        verbose_name="Recorded conflicts",
        help_text="Conflicts entered on a referee, team by team.",
    )
    conflict_rule_organization = models.BooleanField(
        default=True,
        verbose_name="Same organization or school",
        help_text=(
            "A referee and a team that share any organization or school conflict. "
            "Turn off when schools are not a concern at this tournament."
        ),
    )
    conflict_rule_region = models.BooleanField(
        default=True,
        verbose_name="Same region",
        help_text=(
            "A referee and a team that share any RCJ region conflict. Turn off for a "
            "regional tournament, where everyone is from the same region."
        ),
    )
    rest_suggest_candidates = models.BooleanField(
        default=True,
        verbose_name="Suggest other slots when a match is dangerously close to another",
        help_text=(
            "When a match only fits by breaking a team's rest, list several slots to choose "
            "from, not just the earliest."
        ),
    )
    rest_spread_evenly = models.BooleanField(
        default=True,
        verbose_name="Spread dangerously close matches evenly",
        help_text="Prefer the slot that hits teams with the fewest back-to-back matches so far.",
    )
    rest_prefer_low_stakes = models.BooleanField(
        default=False,
        verbose_name="Prefer low-stakes teams",
        help_text=(
            "Prefer the slot that hits teams far from the qualification line in the standings."
        ),
    )
    autoplace_enabled = models.BooleanField(
        default=True,
        help_text=(
            "When off, automatic scheduling (#26) does not run for this "
            "tournament — organizers assign slots and referees manually."
        ),
    )

    last_match_number = models.PositiveIntegerField(
        default=0,
        editable=False,
        help_text=(
            "The highest match number ever given out in this tournament. Counts up only, so a "
            "deleted match's number is never handed out again (soccer.match_numbers). Not "
            "audited: like Match.version it changes on every new match."
        ),
    )

    class Meta:
        verbose_name = "schedule template"
        verbose_name_plural = "schedule templates"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(referees_per_match__lte=5), name="soccer_template_referees_max5"
            ),
            models.CheckConstraint(
                condition=models.Q(referees_per_match_max__isnull=True)
                | (
                    models.Q(referees_per_match_max__lte=5)
                    & models.Q(referees_per_match_max__gte=models.F("referees_per_match"))
                ),
                name="soccer_template_referees_max_range",
            ),
            models.CheckConstraint(
                condition=models.Q(default_match_duration__gt=datetime.timedelta(0)),
                name="soccer_scheduletemplate_match_duration_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(default_period_duration__gt=datetime.timedelta(0)),
                name="soccer_scheduletemplate_period_duration_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(default_half_time_duration__gte=datetime.timedelta(0)),
                name="soccer_scheduletemplate_half_time_non_negative",
            ),
            models.CheckConstraint(
                condition=models.expressions.RawSQL(
                    "default_match_duration >= "
                    "(2 * default_period_duration + default_half_time_duration)",
                    params=(),
                    output_field=models.BooleanField(),
                ),
                name="soccer_scheduletemplate_live_clock_fits_slot",
            ),
        ]

    def __str__(self) -> str:
        return f"ScheduleTemplate({self.tournament})"

    def clean(self):
        super().clean()
        if (
            self.referees_per_match_max is not None
            and self.referees_per_match is not None
            and self.referees_per_match_max < self.referees_per_match
        ):
            raise ValidationError(
                {"referees_per_match_max": "The maximum cannot be below the minimum."}
            )
        durations = (
            self.default_match_duration,
            self.default_period_duration,
            self.default_half_time_duration,
        )
        if None in durations:  # field-level validation reports these
            return
        slot, period, half_time = durations
        if period * 2 + half_time > slot:
            message = "Two periods plus half-time must fit within the slot length."
            raise ValidationError(
                {"default_period_duration": message, "default_half_time_duration": message}
            )


class LeagueScheduleOverrides(models.Model):
    """Optional soccer timing overrides. Null values inherit tournament defaults."""

    league = models.OneToOneField(
        "core.League", on_delete=models.CASCADE, related_name="schedule_overrides"
    )
    # Slot length override; null inherits the tournament default.
    match_duration = models.DurationField(
        null=True,
        blank=True,
        validators=[MinValueValidator(datetime.timedelta(seconds=1))],
    )
    grid_anchor = models.TimeField(
        null=True,
        blank=True,
        verbose_name="Grid start",
        help_text="Overrides the tournament's grid start for this league. Blank inherits it.",
    )

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(match_duration__isnull=True)
                | models.Q(match_duration__gt=datetime.timedelta(0)),
                name="soccer_league_slot_positive",
            ),
        ]

    def __str__(self):
        return f"Schedule overrides ({self.league})"

    def clean(self):
        super().clean()
        if self.league_id and self.league.league_type != "soccer":
            raise ValidationError({"league": "Scheduling overrides are only for Soccer leagues."})


@receiver(post_save, sender=Tournament, dispatch_uid="soccer.create_schedule_template")
def _ensure_schedule_template(sender, instance, created, raw=False, **kwargs):
    """Skipped for ``loaddata`` (``raw``) so fixtures may carry their own template row."""
    if raw or not created:
        return
    ScheduleTemplate.objects.get_or_create(tournament=instance)
