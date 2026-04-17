"""Per-stage configuration for soccer leagues."""

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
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


def max_rounds_for(n):
    """Maximum Swiss rounds for N teams without forcing rematches (§7.2).

    ``N - 1`` for even N (full round-robin length); ``N`` for odd N
    (each team plays every other team AND gets exactly one bye under
    the one-bye-per-team rule). Raises ``ValueError`` for ``n < 2`` —
    Swiss is undefined below that threshold and callers should not
    receive a bogus non-negative answer.
    """
    if n < 2:
        raise ValueError(f"max_rounds_for requires n >= 2, got {n}")
    if n % 2 == 0:
        return n - 1
    return n


class SoccerStageConfig(models.Model):
    """Per-stage, per-type soccer config (OneToOne with ``core.Stage``).

    Exactly one of ``rr_legs``, ``swiss_rounds``, ``se_bracket_size`` is
    set, keyed off ``stage.stage_type``. The DB CheckConstraints enforce
    the at-most-one-set shape and per-field lower bounds; ``clean()``
    enforces the cross-table rules (stage_type match, league_app match,
    power-of-2 bracket size, Swiss feasibility, seed-source sanity).
    """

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
    seed_source_stage = models.ForeignKey(
        Stage,
        # RESTRICT (not PROTECT) so cascading deletes from a common
        # ancestor — typically a whole Tournament — succeed when both
        # the source stage and the config's target stage disappear in
        # the same operation. PROTECT would block the tournament-wide
        # delete path even though the reference is about to be swept.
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

    class Meta:
        ordering = ["stage"]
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
                    models.Q(se_bracket_size__isnull=True) | models.Q(se_bracket_size__gte=2)
                ),
                name="soccer_stageconfig_se_bracket_size_at_least_2",
            ),
            models.CheckConstraint(
                condition=(models.Q(num_qualifiers__isnull=True) | models.Q(num_qualifiers__gte=1)),
                name="soccer_stageconfig_num_qualifiers_positive",
            ),
        ]

    def __str__(self):
        return f"Soccer config: {self.stage}"

    def clean(self):
        """Validate cross-table invariants not expressible in the DB.

        The descriptor (``self.stage``) raises ``Stage.DoesNotExist``
        when the FK is unset (no stage assigned yet) or when ``stage_id``
        points to a pk that is no longer in the DB. Both cases are
        benign here: a caller without a stage also cannot have useful
        type-specific fields to validate, so we fall through to the
        per-field range checks only.
        """
        super().clean()
        errors = {}

        try:
            stage = self.stage
        except Stage.DoesNotExist:
            stage = None

        all_fields = ("rr_legs", "swiss_rounds", "se_bracket_size")
        set_fields = [f for f in all_fields if getattr(self, f) is not None]

        if stage is not None:
            if stage.league_app != SOCCER_LEAGUE_APP:
                errors["__all__"] = (
                    f"SoccerStageConfig only applies to stages with "
                    f"league_app={SOCCER_LEAGUE_APP!r}, got {stage.league_app!r}."
                )
            else:
                expected = _SOCCER_TYPE_FIELD.get(stage.stage_type)
                if expected is None:
                    errors["__all__"] = (
                        f"SoccerStageConfig does not support stage_type "
                        f"{stage.stage_type!r}; expected one of "
                        f"{sorted(_SOCCER_TYPE_FIELD)}."
                    )
                else:
                    for f in set(set_fields) - {expected}:
                        errors[f] = (
                            f"{f} must be null for stage_type="
                            f"{stage.stage_type!r}; only {expected} applies."
                        )
                    if expected not in set_fields:
                        errors[expected] = (
                            f"{expected} is required for stage_type={stage.stage_type!r}."
                        )

        if self.se_bracket_size is not None:
            n = self.se_bracket_size
            if n < 2 or (n & (n - 1)) != 0:
                errors["se_bracket_size"] = (
                    "se_bracket_size must be a power of 2 greater than or equal to 2."
                )

        if self.swiss_rounds is not None and stage is not None and stage.pk is not None:
            n = stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
            # Spec §7.2: Swiss requires N >= 2. For saved stages we can
            # count entries and fail closed; for unsaved stages the
            # count is meaningless and the fixture generator's own
            # feasibility check remains the authoritative gate.
            if n < 2:
                errors["swiss_rounds"] = (
                    f"A Swiss stage needs at least 2 active entries, stage has {n}."
                )
            else:
                r_max = max_rounds_for(n)
                if self.swiss_rounds > r_max:
                    errors["swiss_rounds"] = (
                        f"A Swiss stage with N={n} teams admits at most "
                        f"R_max={r_max} rounds before rematches become "
                        f"mathematically forced."
                    )

        if self.seed_source_stage_id is not None and stage is not None and stage.pk is not None:
            src = self.seed_source_stage
            if src.pk == stage.pk:
                errors["seed_source_stage"] = "seed_source_stage must not be the stage itself."
            elif src.league_app != SOCCER_LEAGUE_APP:
                errors["seed_source_stage"] = (
                    f"seed_source_stage must have league_app="
                    f"{SOCCER_LEAGUE_APP!r}, got {src.league_app!r}."
                )
            elif src.league.tournament_id != stage.league.tournament_id:
                errors["seed_source_stage"] = (
                    "seed_source_stage must belong to the same tournament as the stage."
                )

        if errors:
            raise ValidationError(errors)
