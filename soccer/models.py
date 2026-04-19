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

# Bounded set of single-elim bracket sizes. Powers of two up to 256 cover
# any realistic RCJ tournament. Bounded enumeration lets the DB enforce
# power-of-two cross-backend without bitwise expressions.
SUPPORTED_SE_BRACKET_SIZES = (2, 4, 8, 16, 32, 64, 128, 256)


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
        # Order by the traversed Stage fields, not by `stage` (which
        # orders by `stage_id` — insertion order, not human-meaningful).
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
            # Bounded power-of-two set (portable across backends and
            # safer than a bitwise expression). Keeps raw .update() /
            # .save() honest; clean() still catches over-range at the
            # Python layer with a friendlier message.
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
        ]

    def __str__(self):
        return f"Soccer config: {self.stage}"

    def save(self, *args, **kwargs):
        """Refuse to reassign ``stage`` after the row exists.

        Swapping the OneToOne target either collides with another
        config's stage (IntegrityError) or silently strands the old
        stage's configuration. Admin freezes the field on the change
        form, but a direct ORM ``.save()`` would bypass that. ``.update()``
        still bypasses this, and intentionally so — bulk operations are
        an operator-owned escape hatch.
        """
        if self.pk is not None:
            previous_stage_id = (
                type(self)
                ._base_manager.filter(pk=self.pk)
                .values_list("stage_id", flat=True)
                .first()
            )
            if previous_stage_id is not None and previous_stage_id != self.stage_id:
                raise ValueError(
                    f"SoccerStageConfig.stage is immutable; existing pk={self.pk} "
                    f"is bound to stage_id={previous_stage_id}, refusing to reassign "
                    f"to stage_id={self.stage_id}."
                )
        super().save(*args, **kwargs)

    def clean(self):
        """Validate cross-table invariants not expressible in the DB.

        When ``stage_id`` is unset (e.g. during ModelForm validation
        before the field is populated) we skip the stage-dependent
        checks and rely on per-field range checks. A dangling
        ``stage_id`` pointing at a deleted row is *not* swallowed —
        that's data corruption, not a happy path, and surfacing it as
        ``Stage.DoesNotExist`` to the caller is more useful than
        silently passing validation.
        """
        super().clean()
        errors = {}

        stage = self.stage if self.stage_id is not None else None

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

        if self.swiss_rounds is not None and stage is not None:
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
                # Same-league invariant matches the typical RCJ workflow
                # (RR group → SE finals within one league). Cross-league
                # seeding would need a DAG model that does not exist
                # yet; forbid it explicitly rather than allow nonsense.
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


class VenueAvailability(models.Model):
    """One availability window for a venue on a specific date.

    Multiple windows per (venue, date) are allowed (e.g. a morning/
    afternoon split around a lunch break). ``starts_at`` and
    ``ends_at`` are naive times interpreted in
    ``venue.tournament.timezone`` on the associated ``date`` (parent
    spec §11). Cross-midnight windows are rejected by
    ``ends_at > starts_at``; real cross-midnight cases split into two
    rows on adjacent dates.
    """

    venue = models.ForeignKey(
        "core.Venue",
        on_delete=models.CASCADE,
        related_name="availability",
    )
    date = models.DateField()
    starts_at = models.TimeField()
    ends_at = models.TimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["venue", "date", "starts_at", "id"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(ends_at__gt=models.F("starts_at")),
                name="soccer_venueavailability_ends_after_start",
            ),
        ]
        indexes = [
            models.Index(
                fields=["venue", "date"],
                name="soccer_venueavail_venue_date_idx",
            ),
        ]

    def __str__(self):
        return f"{self.venue} {self.date} {self.starts_at}-{self.ends_at}"
