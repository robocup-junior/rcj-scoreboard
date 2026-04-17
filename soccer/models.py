"""Soccer-app models.

Per spec §5.2 / §7.2. ``core.Stage`` is generic; each per-league app owns
its own config model. ``SoccerStageConfig`` is that model for soccer.
"""

from django.core.exceptions import ValidationError
from django.db import models

from core.models import Stage, StageEntry

STAGE_TYPE_ROUND_ROBIN = "round_robin"
STAGE_TYPE_SWISS = "swiss"
STAGE_TYPE_SINGLE_ELIM = "single_elim"

_SOCCER_TYPE_FIELD = {
    STAGE_TYPE_ROUND_ROBIN: "rr_legs",
    STAGE_TYPE_SWISS: "swiss_rounds",
    STAGE_TYPE_SINGLE_ELIM: "se_bracket_size",
}


def max_rounds_for(n):
    """Maximum Swiss rounds for N teams without forcing rematches.

    Per spec §7.2: ``N - 1`` for even N (full round-robin length);
    ``N`` for odd N (each team plays every other team AND gets exactly
    one bye under the one-bye-per-team rule). Callers must pass
    ``n >= 2``; feasibility of smaller stages is the fixture generator's
    concern.
    """
    if n % 2 == 0:
        return n - 1
    return n


class SoccerStageConfig(models.Model):
    """Per-stage, per-type soccer config (OneToOne with ``core.Stage``).

    Exactly one of ``rr_legs``, ``swiss_rounds``, ``se_bracket_size`` is
    set, keyed off ``stage.stage_type``. A DB CheckConstraint enforces
    the at-most-one-set shape; ``clean()`` enforces the stage-type match
    and per-field ranges (rr_legs ∈ {1,2}, se_bracket_size = 2^k,
    swiss_rounds ≤ ``max_rounds_for(N)``).
    """

    stage = models.OneToOneField(
        Stage,
        on_delete=models.CASCADE,
        related_name="soccer_config",
    )
    rr_legs = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text="Round-robin only: 1 = single, 2 = double (mirror).",
    )
    swiss_rounds = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Swiss only: total rounds intended.",
    )
    se_bracket_size = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Single-elim only: bracket size, must be a power of 2.",
    )
    seed_source_stage = models.ForeignKey(
        Stage,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="seeds_for",
        help_text="Stage whose standings seed this stage (nullable).",
    )
    num_qualifiers = models.PositiveIntegerField(
        null=True,
        blank=True,
        help_text="Top N entries advance to the next stage.",
    )
    auto_seeded_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            # Exactly one of the three type-specific fields is set. Keeps
            # the DB honest even if clean() is bypassed (raw .save()/
            # .update()). The stage_type match itself lives across tables
            # so it can only be enforced in clean(), not the DB.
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
        ]

    def __str__(self):
        return f"SoccerStageConfig for {self.stage}"

    def clean(self):
        """Validate stage-type match, per-field ranges, and Swiss feasibility.

        Uses the descriptor (``self.stage``) rather than ``stage_id`` so the
        check fires even when the FK is assigned to an unsaved Stage — a
        path bulk-import code and form processing may hit before the first
        ``save()``.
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

        if self.rr_legs is not None and self.rr_legs not in (1, 2):
            errors["rr_legs"] = "rr_legs must be 1 or 2."

        if self.se_bracket_size is not None:
            n = self.se_bracket_size
            # Power-of-two with bit trick; also reject 0 and 1 (a bracket
            # with fewer than 2 slots has no final match).
            if n < 2 or (n & (n - 1)) != 0:
                errors["se_bracket_size"] = (
                    "se_bracket_size must be a power of 2 greater than or equal to 2."
                )

        if self.swiss_rounds is not None:
            if self.swiss_rounds < 1:
                errors["swiss_rounds"] = "swiss_rounds must be >= 1."
            elif stage is not None and stage.pk is not None:
                n = stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
                # Only check feasibility once the stage has enough entries
                # to define it. Stages with < 2 active entries are the
                # fixture generator's concern (§7.1 / §7.2).
                if n >= 2:
                    r_max = max_rounds_for(n)
                    if self.swiss_rounds > r_max:
                        errors["swiss_rounds"] = (
                            f"A Swiss stage with N={n} teams admits at most "
                            f"R_max={r_max} rounds before rematches become "
                            f"mathematically forced."
                        )

        if errors:
            raise ValidationError(errors)
