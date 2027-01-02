"""Leagues and their soccer scoring and tiebreak settings."""

from dataclasses import dataclass

from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator, RegexValidator
from django.db import models
from django.db.models.functions import Upper
from django.utils.translation import gettext_noop

from core.models.hours import (
    TimeWindow,
    _day_window_constraint,
    _day_window_errors,
    _time_window,
)
from core.models.tournament import Tournament


@dataclass(frozen=True)
class LeagueScoring:
    """Duck-types as a Tournament for scoring code."""

    points_win: int
    points_draw: int
    points_loss: int
    bye_home_goals: int
    #: Goals of the team that did not forfeit; ``None`` = the organizer types them each time.
    forfeit_goals: int | None = None
    #: Largest goal difference a game counts for in the standings; ``None`` = no cap (#433).
    goal_diff_cap: int | None = None
    #: Criteria after points, in order; a team the list cannot separate shares the place (#432).
    tiebreak_order: tuple[str, ...] = ("goal_difference", "head_to_head")


SOCCER_POINTS_WIN_DEFAULT = 3
SOCCER_POINTS_DRAW_DEFAULT = 1
SOCCER_POINTS_LOSS_DEFAULT = 0
# Rules default: a game counts for at most this goal difference (15:3 counts as 13:3). The
# rules change from year to year, so each league carries its own value (#433).
SOCCER_GOAL_DIFF_CAP_DEFAULT = 10

# Standings tiebreak criteria, applied after points in the league's order (#432). The last
# resort (start number, seed, id) is not listed: it only orders teams that must be ordered.
TIEBREAK_CRITERIA = {
    "goal_difference": gettext_noop("goal difference"),
    "goals_scored": gettext_noop("goals scored"),
    "head_to_head": gettext_noop("head-to-head"),
}
TIEBREAK_ORDER_DEFAULT = ["goal_difference", "head_to_head"]


def default_tiebreak_order():
    return list(TIEBREAK_ORDER_DEFAULT)


def validate_tiebreak_order(value):
    """A list of distinct ``TIEBREAK_CRITERIA`` keys (empty is allowed: points only)."""
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValidationError("The tiebreak order must be a list of criteria.")
    unknown = [v for v in value if v not in TIEBREAK_CRITERIA]
    if unknown:
        raise ValidationError(
            f"Unknown tiebreak criteria: {', '.join(unknown)}. "
            f"Choose from: {', '.join(TIEBREAK_CRITERIA)}."
        )
    if len(set(value)) != len(value):
        raise ValidationError("Each tiebreak criterion can be listed only once.")


class League(models.Model):
    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="leagues")
    name = models.CharField(max_length=100)
    abbrev = models.CharField(
        max_length=10,
        validators=[RegexValidator(r"^[A-Z0-9]+$", "Use uppercase letters and digits only.")],
        help_text="Short code used in URLs and match codes, e.g. IR, VIS, E1SK.",
    )
    order = models.PositiveIntegerField()

    class Type(models.TextChoices):
        SOCCER = "soccer", "Soccer"
        RESCUE = "rescue", "Rescue"
        ONSTAGE = "onstage", "OnStage"

        @classmethod
        def ordered_choices(cls):
            """The types as pickers and filters list them: Rescue, OnStage, Soccer.

            ``choices`` keeps declaration order (it is frozen into migrations).
            """
            return [(t.value, t.label) for t in (cls.RESCUE, cls.ONSTAGE, cls.SOCCER)]

    league_type = models.CharField(
        max_length=16,
        choices=Type.choices,
        default=Type.SOCCER,
        verbose_name="what the league plays",
        help_text="Competition family this league belongs to.",
    )

    # The Documents bar can prefill new documents. Each document keeps its own deadline.
    document_deadline = models.DateTimeField(null=True, blank=True)
    document_deadline_zone = models.CharField(max_length=64, blank=True, default="", db_default="")

    # Soccer-only scoring; Rescue/OnStage leagues keep these NULL.
    points_win = models.PositiveSmallIntegerField(null=True, blank=True)
    points_draw = models.PositiveSmallIntegerField(null=True, blank=True)
    points_loss = models.PositiveSmallIntegerField(null=True, blank=True)
    bye_home_goals = models.PositiveSmallIntegerField(
        default=10, help_text="Goals credited to the present team in a bye win (away gets 0)."
    )
    forfeit_goals = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        help_text=(
            "Goals credited to the other team when a match is forfeited (the forfeiting team "
            "gets 0). Empty: the goals are typed with each forfeit."
        ),
    )
    # NULL day bounds inherit the tournament's daily window; it is both or neither.
    day_starts_at = models.TimeField(
        null=True,
        blank=True,
        help_text=(
            "When play starts each day. Set both times to give this league its own hours, "
            "or leave both blank to use the tournament's."
        ),
    )
    day_ends_at = models.TimeField(null=True, blank=True, help_text="When play ends each day.")
    goal_diff_cap = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        default=SOCCER_GOAL_DIFF_CAP_DEFAULT,
        validators=[MinValueValidator(1)],
        help_text=(
            "Most goals of difference one match counts for in the standings (15:3 counts as "
            "13:3 with 10). Results keep the actual score. Empty = no cap."
        ),
    )
    tiebreak_order = models.JSONField(
        default=default_tiebreak_order,
        validators=[validate_tiebreak_order],
        help_text=(
            "How the standings separate teams level on points, in order: goal_difference, "
            "goals_scored, head_to_head. Teams still level share the place."
        ),
    )
    table_type = models.CharField(
        max_length=20,
        blank=True,
        verbose_name="field type",
        help_text=(
            "The kind of field this league plays on. New fields of that type start with this "
            "league ticked."
        ),
    )
    catalog_key = models.CharField(
        max_length=40,
        blank=True,
        default="",
        help_text="Which standard league of the catalog this is (core.league_catalog).",
    )
    final_ranking_published_at = models.DateTimeField(
        null=True,
        blank=True,
        editable=False,
        help_text=(
            "When an organizer published the league's final ranking (D-V4-14); empty means internal: "
            "the public sees live standings only."
        ),
    )
    final_ranking_published_places = models.JSONField(
        null=True,
        blank=True,
        editable=False,
        help_text=(
            "The place overrides of the last stage as they were when the final ranking was "
            'published, {"stage": stage id, "places": {team id: place}}. The public sees '
            "these; a later change is an unpublished change."
        ),
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["tournament", "order", "name"]
        constraints = [
            _day_window_constraint("core_league"),
            models.UniqueConstraint(
                "tournament", Upper("abbrev"), name="core_league_tournament_abbrev_ci_uniq"
            ),
            models.UniqueConstraint(
                fields=["tournament", "catalog_key"],
                condition=~models.Q(catalog_key=""),
                name="core_league_tournament_catalog_key_uniq",
            ),
            models.UniqueConstraint(
                fields=["tournament", "name"], name="core_league_tournament_name_uniq"
            ),
            models.UniqueConstraint(
                fields=["tournament", "order"], name="core_league_tournament_order_uniq"
            ),
            models.CheckConstraint(
                condition=models.Q(league_type__in=["soccer", "rescue", "onstage"]),
                name="core_league_type_valid",
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.tournament})"

    def save(self, *args, **kwargs):
        if self.abbrev:
            self.abbrev = self.abbrev.upper()
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        errors = _day_window_errors(self.day_starts_at, self.day_ends_at)
        if errors:
            raise ValidationError(errors)

    def time_window(self) -> TimeWindow | None:
        """The league's own daily window, else the tournament's, else ``None``."""
        return _time_window(self) or self.tournament.time_window()

    def scoring(self) -> LeagueScoring:
        """Soccer scoring; the defaults only cover direct-ORM rows that bypassed the forms."""
        if self.league_type != self.Type.SOCCER:
            raise ValueError(
                f"League {self.pk} is {self.league_type!r}; soccer scoring is unavailable."
            )
        return LeagueScoring(
            points_win=(
                self.points_win if self.points_win is not None else SOCCER_POINTS_WIN_DEFAULT
            ),
            points_draw=(
                self.points_draw if self.points_draw is not None else SOCCER_POINTS_DRAW_DEFAULT
            ),
            points_loss=(
                self.points_loss if self.points_loss is not None else SOCCER_POINTS_LOSS_DEFAULT
            ),
            bye_home_goals=self.bye_home_goals,
            forfeit_goals=self.forfeit_goals,
            goal_diff_cap=self.goal_diff_cap,
            tiebreak_order=tuple(self.tiebreak_order),
        )
