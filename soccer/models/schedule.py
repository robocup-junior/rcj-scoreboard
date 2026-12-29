"""Field availability windows and per-tournament scheduling defaults."""

import datetime

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils.translation import gettext_lazy as _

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

    Without a mark (and without windows) a day follows the live default of ``core.calendar.hours``: the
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
        verbose_name=_("Grid start"),
        help_text=(
            "The first slot of each playing day starts here, in every league that has no start "  # not translated
            "of its own. Blank: the earliest opening of a field the league can use that day."
        ),
    )
    referees_per_match = models.PositiveSmallIntegerField(
        default=1,
        validators=[MaxValueValidator(5)],
        verbose_name=_("Minimum referees per match"),
        help_text=_(
            "Referees assigned by automatic scheduling to each match (0-5). Zero allows "
            "scheduling without referees."
        ),
    )
    rest_threshold_minutes = models.PositiveSmallIntegerField(
        default=30,
        validators=[MaxValueValidator(240)],
        verbose_name=_("Rest between a team's matches (minutes)"),
        help_text=(
            "Warn when a team would play two matches less than this many minutes apart. "  # not translated
            "Automatic scheduling keeps teams this far apart. A warning never refuses anything: you "
            'confirm it with "anyway". 0 turns the warning off.'
        ),
    )
    transition_minutes = models.PositiveSmallIntegerField(
        default=15,
        validators=[MaxValueValidator(240)],
        verbose_name=_("Transition between a team's other items (minutes)"),
        help_text=_(
            "Warn when a team's non-match items (a briefing, an interview, a shift) leave "
            "less than this many minutes between them. 0 turns the warning off."
        ),
    )
    referees_per_match_max = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MaxValueValidator(5)],
        verbose_name=_("Maximum referees per match"),
        help_text=_(
            "The referee planner never gives a match more than this many (at most 5). "
            "Blank: one more than the minimum."
        ),
    )
    # Which conflicts of interest between a referee and a team are enforced (#382, #393):
    # auto-place never places such a pair, and a manual assignment asks for a confirmation.
    conflict_rule_recorded = models.BooleanField(
        default=True,
        verbose_name=_("Recorded conflicts"),
        help_text=_("Conflicts entered on a referee, team by team."),
    )
    conflict_rule_organization = models.BooleanField(
        default=True,
        verbose_name=_("Same organization or school"),
        help_text=_(
            "A referee and a team that share any organization or school conflict. "
            "Turn off when schools are not a concern at this tournament."
        ),
    )
    conflict_rule_region = models.BooleanField(
        default=True,
        verbose_name=_("Same region"),
        help_text=_(
            "A referee and a team that share any RCJ region conflict. Turn off for a "
            "regional tournament, where everyone is from the same region."
        ),
    )
    rest_suggest_candidates = models.BooleanField(
        default=True,
        verbose_name=_("Suggest other slots when a match is dangerously close to another"),
        help_text=_(
            "When a match only fits by breaking a team's rest, list several slots to choose "
            "from, not just the earliest."
        ),
    )
    rest_spread_evenly = models.BooleanField(
        default=True,
        verbose_name=_("Spread dangerously close matches evenly"),
        help_text=_("Prefer the slot that hits teams with the fewest back-to-back matches so far."),
    )
    rest_prefer_low_stakes = models.BooleanField(
        default=False,
        verbose_name=_("Prefer low-stakes teams"),
        help_text=_(
            "Prefer the slot that hits teams far from the qualification line in the standings."
        ),
    )
    autoplace_enabled = models.BooleanField(
        default=True,
        help_text=(
            "When off, automatic scheduling (#26) does not run for this "  # not translated
            "tournament — organizers assign slots and referees manually."
        ),
    )

    last_match_number = models.PositiveIntegerField(
        default=0,
        editable=False,
        help_text=(
            "The highest match number ever given out in this tournament. Counts up only, so a "  # not translated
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
        return f"ScheduleTemplate({self.tournament})"  # not translated

    @property
    def short_notice_minutes(self) -> int:
        """How soon from now a created, moved or published item counts as short notice: the one
        "Minimum rest before match" setting (ST-03; the second setting is gone, so a reader that
        still asks for the short-notice time gets the same number)."""
        return self.rest_threshold_minutes

    def clean(self):
        super().clean()
        if (
            self.referees_per_match_max is not None
            and self.referees_per_match is not None
            and self.referees_per_match_max < self.referees_per_match
        ):
            raise ValidationError(
                {"referees_per_match_max": _("The maximum cannot be below the minimum.")}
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
            message = _("Two periods plus half-time must fit within the slot length.")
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
        verbose_name=_("Grid start"),
        help_text="Overrides the tournament's grid start for this league. Blank inherits it.",  # not translated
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
        return f"Schedule overrides ({self.league})"  # not translated

    def clean(self):
        super().clean()
        if self.league_id and self.league.league_type != "soccer":
            raise ValidationError(
                {"league": "Scheduling overrides are only for Soccer leagues."}  # not translated
            )


@receiver(post_save, sender=Tournament, dispatch_uid="soccer.create_schedule_template")
def _ensure_schedule_template(sender, instance, created, raw=False, **kwargs):
    """Skipped for ``loaddata`` (``raw``) so fixtures may carry their own template row."""
    if raw or not created:
        return
    ScheduleTemplate.objects.get_or_create(tournament=instance)
