"""Per-stage soccer configuration and the stage-type vocabulary."""

from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models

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

# Bounded so the DB can enforce power-of-two without bitwise expressions.
SUPPORTED_SE_BRACKET_SIZES = (2, 4, 8, 16, 32, 64, 128, 256)
# The Berger generator only knows single and mirrored double round-robin.
SUPPORTED_RR_LEGS = (1, 2)

_ROUND_NAMES = {2: "Final", 4: "Semi-finals", 8: "Quarter-finals"}


def bracket_size_label(n):
    """Name a bracket by its first round: ``4`` is "Semi-finals (4 teams)"."""
    name = _ROUND_NAMES.get(n, f"Round of {n}")
    return f"{name} ({n} teams)"


def bracket_size_choices():
    """``(size, label)`` pairs in ascending order, for the stage form."""
    return [(n, bracket_size_label(n)) for n in sorted(SUPPORTED_SE_BRACKET_SIZES)]


def max_rounds_for(n):
    """Maximum Swiss rounds for ``n`` teams without a forced rematch (N-1 even, N odd)."""
    if n < 2:
        raise ValueError(f"max_rounds_for requires n >= 2, got {n}")
    return n - 1 if n % 2 == 0 else n


class SoccerStageConfig(models.Model):
    """Exactly one of ``rr_legs`` / ``swiss_rounds`` / ``se_bracket_size`` is set, per stage type."""

    class RRLegs(models.IntegerChoices):
        SINGLE = 1, "Single round-robin"
        DOUBLE = 2, "Double round-robin (mirror)"

    stage = models.OneToOneField(
        Stage,
        on_delete=models.CASCADE,
        related_name="soccer_config",
        limit_choices_to={"league_app": SOCCER_LEAGUE_APP},
    )
    rr_legs = models.PositiveSmallIntegerField(
        choices=RRLegs.choices,
        null=True,
        blank=True,
        help_text="Round-robin only: 1 = single, 2 = double (mirror).",
    )
    swiss_rounds = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
        help_text="Swiss only: total rounds intended.",
    )
    se_bracket_size = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(2)],
        help_text="Single-elim only: bracket size, must be a power of 2.",
    )
    third_place_match = models.BooleanField(
        default=True,
        verbose_name="Play a third-place match",
        help_text="Single-elim only: the losing semi-finalists play for third place.",
    )
    seed_source_stage = models.ForeignKey(
        Stage,
        # RESTRICT (not PROTECT) so a tournament-wide cascade can sweep both stages together.
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="seeds_for",
        limit_choices_to={"league_app": SOCCER_LEAGUE_APP},
        help_text="Stage whose standings seed this stage (nullable).",
    )
    num_qualifiers = models.PositiveIntegerField(
        null=True,
        blank=True,
        validators=[MinValueValidator(1)],
        help_text="Top N entries advance to the next stage.",
    )
    auto_seeded_at = models.DateTimeField(null=True, blank=True)
    referees_per_match = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MaxValueValidator(5)],
        help_text=(
            "Auto-place gives each match of this stage this many referees. "
            "Blank uses the tournament's schedule setting."
        ),
    )
    referees_per_match_max = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MaxValueValidator(5)],
        help_text=(
            "The referee planner never gives a match of this stage more than this many "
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
                condition=(models.Q(rr_legs__isnull=True) | models.Q(rr_legs__in=[1, 2])),
                name="soccer_stageconfig_rr_legs_valid",
            ),
            models.CheckConstraint(
                condition=(models.Q(swiss_rounds__isnull=True) | models.Q(swiss_rounds__gte=1)),
                name="soccer_stageconfig_swiss_rounds_positive",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(se_bracket_size__isnull=True)
                    | models.Q(se_bracket_size__in=SUPPORTED_SE_BRACKET_SIZES)
                ),
                name="soccer_stageconfig_se_bracket_size_power_of_two",
            ),
            models.CheckConstraint(
                condition=(models.Q(num_qualifiers__isnull=True) | models.Q(num_qualifiers__gte=1)),
                name="soccer_stageconfig_num_qualifiers_positive",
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
        return f"Soccer config: {self.stage}"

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
                    f"SoccerStageConfig.stage is immutable; existing pk={self.pk} "
                    f"is bound to stage_id={previous}, refusing to reassign "
                    f"to stage_id={self.stage_id}."
                )
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        errors = {}
        stage = self.stage if self.stage_id is not None else None
        set_fields = {f for f in _SOCCER_TYPE_FIELD.values() if getattr(self, f) is not None}

        if stage is not None:
            expected = _SOCCER_TYPE_FIELD.get(stage.stage_type)
            if stage.league_app != SOCCER_LEAGUE_APP:
                errors["__all__"] = (
                    f"SoccerStageConfig only applies to stages with "
                    f"league_app={SOCCER_LEAGUE_APP!r}, got {stage.league_app!r}."
                )
            elif expected is None:
                errors["__all__"] = (
                    f"SoccerStageConfig does not support stage_type "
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

        if (
            self.referees_per_match_max is not None
            and self.referees_per_match is not None
            and self.referees_per_match_max < self.referees_per_match
        ):
            errors["referees_per_match_max"] = "The maximum cannot be below the minimum."

        n = self.se_bracket_size
        if n is not None and (n < 2 or n & (n - 1)):
            errors["se_bracket_size"] = (
                "se_bracket_size must be a power of 2 greater than or equal to 2."
            )

        if self.swiss_rounds is not None and stage is not None:
            n = stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
            if n < 2:
                errors["swiss_rounds"] = (
                    f"A Swiss stage needs at least 2 active entries, stage has {n}."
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
