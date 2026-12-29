"""Per-stage soccer configuration and the stage-type vocabulary."""

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.translation import gettext, gettext_lazy

from core.models import Stage, StageEntry

SOCCER_LEAGUE_APP = "soccer"

STAGE_TYPE_ROUND_ROBIN = "round_robin"
STAGE_TYPE_SWISS = "swiss"
STAGE_TYPE_SINGLE_ELIM = "single_elim"

_SOCCER_TYPE_FIELD = {
    STAGE_TYPE_ROUND_ROBIN: "rr_legs",
    STAGE_TYPE_SWISS: "swiss_rounds",
    STAGE_TYPE_SINGLE_ELIM: "se_bracket_size",
}

# A sanity bound for a typo (each leg adds a full round robin of matches); triple is common.
MAX_RR_LEGS = 10

# Bounded so the DB can enforce power-of-two without bitwise expressions.
SUPPORTED_SE_BRACKET_SIZES = (2, 4, 8, 16, 32, 64, 128, 256)

KNOCKOUT_BRACKET = "bracket"
KNOCKOUT_PAGE_PLAYOFF = "page_playoff"
KNOCKOUT_FINAL_THIRD = "final_third"
# One round and nothing else: the semi-finals (4), the quarter-finals (8) or the round of 16.
KNOCKOUT_SINGLE_ROUND = "single_round"
SINGLE_ROUND_SIZES = (4, 8, 16)
# The page playoff stores 3 teams, or 4 with a third-place match, in ``se_bracket_size``, so
# capacity (auto-seed, the cut, advance) reads it like any bracket size.
PAGE_PLAYOFF_SIZES = (3, 4)
# Final and third place, no semi-finals: 1v2 for the title, 3v4 for third place.
FINAL_THIRD_SIZE = 4
# Stored only: a Final stage with the third-place tick is saved as this format (the 2 winners
# and the 2 losers of the stage before). It is no longer an entry of ``knockout_choices``.
KNOCKOUT_FORMAT_CHOICES = [
    (KNOCKOUT_BRACKET, gettext_lazy("Bracket")),
    (KNOCKOUT_PAGE_PLAYOFF, gettext_lazy("Page playoff")),
    (KNOCKOUT_FINAL_THIRD, gettext_lazy("Final and third place")),
    (KNOCKOUT_SINGLE_ROUND, gettext_lazy("Single round")),
]


def bracket_size_label(n):
    """Name a bracket by its first round: ``2`` is "Final (2 teams)", ``4`` is "Bracket of 4
    (plays through to the final)"."""
    if n == 2:
        return gettext("Final (2 teams)")
    return gettext("Bracket of %(size)s (plays through to the final)") % {"size": n}


def single_round_label(n):
    """Name a single-round stage: ``4`` is "Semi-finals (4 teams, the semis only)"."""
    if n == 4:
        return gettext("Semi-finals (4 teams, the semis only)")
    if n == 8:
        return gettext("Quarter-finals (8 teams, the quarters only)")
    return gettext("Round of %(size)s (%(size)s teams, that round only)") % {"size": n}


def knockout_label(knockout_format, size):
    """Name what a knockout starts with: a bracket by its first round, else the format."""
    if knockout_format == KNOCKOUT_PAGE_PLAYOFF:
        return gettext("Page playoff (%(size)s teams)") % {"size": size}
    if knockout_format == KNOCKOUT_FINAL_THIRD:
        return gettext("Final and third place (%(size)s teams)") % {"size": size}
    if knockout_format == KNOCKOUT_SINGLE_ROUND:
        return single_round_label(size)
    return bracket_size_label(size)


_ROUND_PREFIX = "round:"


def knockout_choices():
    """``(value, label)`` for the stage form, from the shortest knockout to the longest.

    Every choice does exactly what its name says: the Final (``"2"``), one round only
    (``"round:4"`` semi-finals, ``"round:8"``, ``"round:16"``), the page playoff (its format
    name), or a bracket that plays through to the final (its size, ``"4"``, ``"8"`` ...).
    "Final and third place" is not an entry: it is the Final with the third-place tick.
    """
    sizes = sorted(SUPPORTED_SE_BRACKET_SIZES)
    return [
        ("2", bracket_size_label(2)),
        *((f"{_ROUND_PREFIX}{n}", single_round_label(n)) for n in SINGLE_ROUND_SIZES),
        (
            KNOCKOUT_PAGE_PLAYOFF,
            gettext("Page playoff (1st waits in the final; 2nd plays 3rd)"),
        ),
        *((str(n), bracket_size_label(n)) for n in sizes if n >= 4),
    ]


def parse_knockout_choice(value, *, third_place_match):
    """``(knockout_format, se_bracket_size)`` for a form value from ``knockout_choices``.

    The Final ("2") with the third-place tick is a final and a small final: it takes four teams,
    the 2 winners and the 2 losers of the semi-finals before it (places 1-4 of that stage),
    seeds 1 v 2 for the title and 3 v 4 for third place."""
    if value == KNOCKOUT_PAGE_PLAYOFF:
        return KNOCKOUT_PAGE_PLAYOFF, 3 + bool(third_place_match)
    if str(value).startswith(_ROUND_PREFIX):
        return KNOCKOUT_SINGLE_ROUND, int(value[len(_ROUND_PREFIX) :])
    if value in (KNOCKOUT_FINAL_THIRD, "2") and (
        third_place_match or value == KNOCKOUT_FINAL_THIRD
    ):
        return KNOCKOUT_FINAL_THIRD, FINAL_THIRD_SIZE
    return KNOCKOUT_BRACKET, int(value)


def knockout_choice_for(config):
    """The ``knockout_choices`` value that describes ``config`` (a stored final and third place
    is the Final, with the third-place tick)."""
    if config.knockout_format == KNOCKOUT_BRACKET:
        return str(config.se_bracket_size)
    if config.knockout_format == KNOCKOUT_FINAL_THIRD:
        return "2"
    if config.knockout_format == KNOCKOUT_SINGLE_ROUND:
        return f"{_ROUND_PREFIX}{config.se_bracket_size}"
    return config.knockout_format


def plays_third_place(config) -> bool:
    """Whether the stage's third-place tick is on: what the form shows and the series row holds.
    A plain final (a bracket of 2) has no third place, whatever the stored flag says."""
    if config.knockout_format == KNOCKOUT_FINAL_THIRD:
        return True
    if config.knockout_format == KNOCKOUT_SINGLE_ROUND:
        return False  # one round, nothing else: never a third-place match
    if config.knockout_format == KNOCKOUT_PAGE_PLAYOFF:
        return config.se_bracket_size == 4
    return bool(config.third_place_match) and (config.se_bracket_size or 0) >= 4


def max_rounds_for(n):
    """Maximum Swiss rounds for ``n`` teams without a forced rematch (N-1 even, N odd)."""
    if n < 2:
        raise ValueError(f"max_rounds_for requires n >= 2, got {n}")
    return n - 1 if n % 2 == 0 else n


class SoccerStageConfig(models.Model):
    """Exactly one of ``rr_legs`` / ``swiss_rounds`` / ``se_bracket_size`` is set, per stage type."""

    stage = models.OneToOneField(
        Stage,
        on_delete=models.CASCADE,
        related_name="soccer_config",
        limit_choices_to={"league_app": SOCCER_LEAGUE_APP},
    )
    rr_legs = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1), MaxValueValidator(MAX_RR_LEGS)],
        help_text="Round-robin only: how many times each pair plays (2 = double, 3 = triple).",  # not translated
    )
    swiss_rounds = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
        help_text="Swiss only: total rounds intended.",  # not translated
    )
    auto_pair_next_round = models.BooleanField(
        default=False,
        verbose_name="Pair the next round automatically when all results are in",  # not translated
        help_text=(
            "Swiss only: when the last result of a round is saved, the next round is paired "  # not translated
            "at once (never beyond the planned rounds). Its matches stay internal, and a "
            "to-do reminds you to schedule and publish them."
        ),
    )
    se_bracket_size = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(2)],
        help_text="Single-elim only: bracket size, must be a power of 2.",  # not translated
    )
    third_place_match = models.BooleanField(
        default=True,
        verbose_name="Play a third-place match",  # not translated
        help_text="Single-elim only: the losing semi-finalists play for third place.",  # not translated
    )
    knockout_format = models.CharField(
        max_length=16,
        choices=KNOCKOUT_FORMAT_CHOICES,
        default=KNOCKOUT_BRACKET,
        help_text="Single-elim only: a seeded bracket, a page playoff, or a final and third place.",  # not translated
    )
    seed_source_stage = models.ForeignKey(
        Stage,
        # RESTRICT (not PROTECT) so a tournament-wide cascade can sweep both stages together.
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="seeds_for",
        limit_choices_to={"league_app": SOCCER_LEAGUE_APP},
        help_text="Stage whose standings seed this stage (nullable).",  # not translated
    )
    # The receiving stage decides what it takes from its source's standings ("places X-Y"),
    # so several stages can draw from one source (Finals 1-4, Consolation 5-8).
    takes_from_place = models.PositiveIntegerField(
        default=1,
        validators=[MinValueValidator(1)],
        help_text="First place of the source standings this stage takes.",  # not translated
    )
    takes_to_place = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
        help_text="Last place it takes; empty takes every team from the first place on.",  # not translated
    )
    takes_left_out = models.BooleanField(
        default=False,
        help_text=(
            "Takes the teams the stage before left out: the next places of the same source, "  # not translated
            "after the places an earlier stage takes from it (a consolation stage)."
        ),
    )
    auto_seeded_at = models.DateTimeField(null=True, blank=True)
    referees_per_match = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MaxValueValidator(5)],
        help_text=(
            "Automatic scheduling gives each match of this stage this many referees. "  # not translated
            "Blank uses the tournament's schedule setting."
        ),
    )
    referees_per_match_max = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MaxValueValidator(5)],
        help_text=(
            "The referee planner never gives a match of this stage more than this many "  # not translated
            "(at most 5). Blank uses the tournament's setting."
        ),
    )

    class Meta:
        ordering = ["stage__league", "stage__order"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    (
                        models.Q(rr_legs__isnull=False)
                        & models.Q(swiss_rounds__isnull=True)
                        & models.Q(se_bracket_size__isnull=True)
                    )
                    | (
                        models.Q(rr_legs__isnull=True)
                        & models.Q(swiss_rounds__isnull=False)
                        & models.Q(se_bracket_size__isnull=True)
                    )
                    | (
                        models.Q(rr_legs__isnull=True)
                        & models.Q(swiss_rounds__isnull=True)
                        & models.Q(se_bracket_size__isnull=False)
                    )
                ),
                name="soccer_stageconfig_exactly_one_type_field",
            ),
            models.CheckConstraint(
                condition=(models.Q(rr_legs__isnull=True) | models.Q(rr_legs__gte=1)),
                name="soccer_stageconfig_rr_legs_valid",
            ),
            models.CheckConstraint(
                condition=(models.Q(swiss_rounds__isnull=True) | models.Q(swiss_rounds__gte=1)),
                name="soccer_stageconfig_swiss_rounds_positive",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(se_bracket_size__isnull=True)
                    | (
                        models.Q(knockout_format=KNOCKOUT_BRACKET)
                        & models.Q(se_bracket_size__in=SUPPORTED_SE_BRACKET_SIZES)
                    )
                    | (
                        models.Q(knockout_format=KNOCKOUT_PAGE_PLAYOFF)
                        & models.Q(se_bracket_size__in=PAGE_PLAYOFF_SIZES)
                    )
                    | (
                        models.Q(knockout_format=KNOCKOUT_FINAL_THIRD)
                        & models.Q(se_bracket_size=FINAL_THIRD_SIZE)
                    )
                    | (
                        models.Q(knockout_format=KNOCKOUT_SINGLE_ROUND)
                        & models.Q(se_bracket_size__in=SINGLE_ROUND_SIZES)
                        & models.Q(third_place_match=False)
                    )
                ),
                name="soccer_stageconfig_se_bracket_size_valid",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(knockout_format__in=[f for f, _ in KNOCKOUT_FORMAT_CHOICES])
                    # Only a knockout stage has a format other than the default.
                    & (
                        models.Q(knockout_format=KNOCKOUT_BRACKET)
                        | models.Q(se_bracket_size__isnull=False)
                    )
                ),
                name="soccer_stageconfig_knockout_format_valid",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(takes_from_place__gte=1)
                    & (
                        models.Q(takes_to_place__isnull=True)
                        | models.Q(takes_to_place__gte=models.F("takes_from_place"))
                    )
                ),
                name="soccer_stageconfig_takes_places_valid",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(referees_per_match__isnull=True) | models.Q(referees_per_match__lte=5)
                ),
                name="soccer_stageconfig_referees_max5",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(referees_per_match_max__isnull=True)
                    | (
                        models.Q(referees_per_match_max__lte=5)
                        & (
                            models.Q(referees_per_match__isnull=True)
                            | models.Q(referees_per_match_max__gte=models.F("referees_per_match"))
                        )
                    )
                ),
                name="soccer_stageconfig_referees_max_range",
            ),
        ]

    def __str__(self):
        return f"Soccer config: {self.stage}"  # not translated

    def save(self, *args, **kwargs):
        """``stage`` is immutable once saved (``.update()`` remains the operator escape hatch)."""
        if self.pk is not None:
            previous = (
                type(self)
                ._base_manager.filter(pk=self.pk)
                .values_list("stage_id", flat=True)
                .first()
            )
            if previous is not None and previous != self.stage_id:
                raise ValueError(
                    f"SoccerStageConfig.stage is immutable; existing pk={self.pk} "  # not translated
                    f"is bound to stage_id={previous}, refusing to reassign "
                    f"to stage_id={self.stage_id}."
                )
        super().save(*args, **kwargs)

    def _clean_knockout(self, errors):
        n = self.se_bracket_size
        if n is None:
            if self.knockout_format != KNOCKOUT_BRACKET:
                errors["knockout_format"] = (
                    "Only a single-elimination stage has a knockout format."  # not translated
                )
        elif self.knockout_format == KNOCKOUT_PAGE_PLAYOFF:
            if n not in PAGE_PLAYOFF_SIZES:
                errors["se_bracket_size"] = "A page playoff takes 3 teams, or 4 with a third place."
            elif n != 3 + self.third_place_match:
                errors["se_bracket_size"] = (
                    "A page playoff takes 4 teams with a third-place match and 3 without."
                )
        elif self.knockout_format == KNOCKOUT_FINAL_THIRD:
            if n != FINAL_THIRD_SIZE:
                errors["se_bracket_size"] = (
                    "Final and third place takes exactly 4 teams."  # not translated
                )
            elif not self.third_place_match:
                errors["third_place_match"] = (
                    "Final and third place always plays for third."  # not translated
                )
        elif self.knockout_format == KNOCKOUT_SINGLE_ROUND:
            if n not in SINGLE_ROUND_SIZES:
                errors["se_bracket_size"] = "A single round takes 4, 8 or 16 teams."
            elif self.third_place_match:
                errors["third_place_match"] = "A single round never plays a third-place match."
        elif n < 2 or n & (n - 1):
            errors["se_bracket_size"] = (
                "se_bracket_size must be a power of 2 greater than or equal to 2."
            )

    def clean(self):
        super().clean()
        errors = {}
        stage = self.stage if self.stage_id is not None else None
        set_fields = {f for f in _SOCCER_TYPE_FIELD.values() if getattr(self, f) is not None}

        if stage is not None:
            expected = _SOCCER_TYPE_FIELD.get(stage.stage_type)
            if stage.league_app != SOCCER_LEAGUE_APP:
                errors["__all__"] = (
                    f"SoccerStageConfig only applies to stages with "  # not translated
                    f"league_app={SOCCER_LEAGUE_APP!r}, got {stage.league_app!r}."
                )
            elif expected is None:
                errors["__all__"] = (
                    f"SoccerStageConfig does not support stage_type "  # not translated
                    f"{stage.stage_type!r}; expected one of {sorted(_SOCCER_TYPE_FIELD)}."
                )
            else:
                for f in set_fields - {expected}:
                    errors[f] = (
                        f"{f} must be null for stage_type={stage.stage_type!r}; "
                        f"only {expected} applies."
                    )
                if expected not in set_fields:
                    errors[expected] = (
                        f"{expected} is required for stage_type={stage.stage_type!r}."
                    )

        self._clean_knockout(errors)
        if (
            self.referees_per_match_max is not None
            and self.referees_per_match is not None
            and self.referees_per_match_max < self.referees_per_match
        ):
            errors["referees_per_match_max"] = (
                "The maximum cannot be below the minimum."  # not translated
            )

        if self.swiss_rounds is not None and stage is not None:
            n = stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
            if n < 2:
                errors["swiss_rounds"] = (
                    f"A Swiss stage needs at least 2 active teams, stage has {n}."
                )
            elif self.swiss_rounds > max_rounds_for(n):
                errors["swiss_rounds"] = (
                    f"A Swiss stage with N={n} teams admits at most "
                    f"R_max={max_rounds_for(n)} rounds before rematches become "
                    f"mathematically forced."
                )

        if self.seed_source_stage_id is not None and stage is not None:
            src = self.seed_source_stage
            if src.pk == stage.pk:
                errors["seed_source_stage"] = "seed_source_stage must not be the stage itself."
            elif src.league_app != SOCCER_LEAGUE_APP:
                errors["seed_source_stage"] = (
                    f"seed_source_stage must have league_app="
                    f"{SOCCER_LEAGUE_APP!r}, got {src.league_app!r}."
                )
            elif src.league_id != stage.league_id:
                errors["seed_source_stage"] = (
                    "seed_source_stage must belong to the same league as the stage."
                )
            elif src.order >= stage.order:
                errors["seed_source_stage"] = (
                    "seed_source_stage must come before the stage "
                    f"(source order {src.order}, target order {stage.order})."
                )

        if errors:
            raise ValidationError(errors)
