"""Saved venue screens: what a screen shows (``ScreenConfig``), screens that show the same
(``ScreenGroup``) and one TV with its own link (``Screen``). ``core.calendar.screen_setting``
turns a configuration into the ``Setting`` the renderer reads.
"""

import secrets
import string

from django.db import models

from core.calendar.screen_setting import (
    DEFAULT_PANELS,
    LANDSCAPE,
    MODES,
    ORIENTATIONS,
    PANELS,
    PER_LOCATION,
    RESULTS_PER_LOCATION,
    ROTATE,
    SECONDS,
    SIZE_42,
    SIZES,
    STANDINGS_TOP,
    Setting,
    Shape,
)
from core.models.league import League
from core.models.tournament import Tournament

SCREEN_CODE_ALPHABET = string.ascii_lowercase + string.digits
SCREEN_CODE_LENGTH = 8


def default_panels() -> list:
    return list(DEFAULT_PANELS)


def generate_screen_code() -> str:
    return "".join(secrets.choice(SCREEN_CODE_ALPHABET) for _ in range(SCREEN_CODE_LENGTH))


class ScreenConfig(models.Model):
    """What a screen shows: leagues, mode, panels and their options."""

    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="screen_configs"
    )
    name = models.CharField(max_length=60)
    leagues = models.ManyToManyField(League, related_name="screen_configs")
    mode = models.CharField(max_length=10, choices=MODES, default=ROTATE)
    panels = models.JSONField(default=default_panels)
    now_mark = models.BooleanField("Mark what is playing now", default=True)
    seconds = models.PositiveSmallIntegerField(
        "Seconds per page", choices=[(s, f"{s} s") for s in SECONDS], default=Setting.seconds
    )
    per_location = models.PositiveSmallIntegerField(
        "Up next per location",
        choices=[(n, str(n)) for n in PER_LOCATION],
        default=Setting.per_location,
    )
    results_per_location = models.PositiveSmallIntegerField(
        "Results per location",
        choices=[(n, str(n)) for n in RESULTS_PER_LOCATION],
        default=Setting.results_per_location,
    )
    standings_top = models.PositiveSmallIntegerField(
        "Standings rows per league",
        choices=[(n, str(n)) for n in STANDINGS_TOP],
        default=Setting.standings_top,
    )
    qr = models.BooleanField("Show the QR code", default=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name"], name="core_screenconfig_tournament_name_uniq"
            )
        ]

    def __str__(self):
        return self.name

    def panel_labels(self) -> list[str]:
        return [label for key, label in PANELS if key in self.panels]


class ScreenGroup(models.Model):
    """Screens that show the same configurations at the same moment."""

    tournament = models.ForeignKey(
        Tournament, on_delete=models.CASCADE, related_name="screen_groups"
    )
    name = models.CharField(max_length=60)
    configs = models.ManyToManyField(
        ScreenConfig, blank=True, related_name="groups", verbose_name="configurations"
    )

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name"], name="core_screengroup_tournament_name_uniq"
            )
        ]

    def __str__(self):
        return self.name


class Screen(models.Model):
    """One TV: its own link (``code``), its shape, and a group or its own configurations."""

    tournament = models.ForeignKey(Tournament, on_delete=models.CASCADE, related_name="screens")
    name = models.CharField(max_length=60)
    code = models.CharField(max_length=SCREEN_CODE_LENGTH, unique=True, editable=False)
    size = models.CharField(max_length=4, choices=SIZES, default=SIZE_42)
    orientation = models.CharField(max_length=10, choices=ORIENTATIONS, default=LANDSCAPE)
    group = models.ForeignKey(
        ScreenGroup,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="screens",
        help_text="A screen in a group shows the group's configurations, not its own.",
    )
    configs = models.ManyToManyField(
        ScreenConfig, blank=True, related_name="screens", verbose_name="configurations"
    )

    class Meta:
        ordering = ["name", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "name"], name="core_screen_tournament_name_uniq"
            )
        ]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        while not self.code:
            code = generate_screen_code()
            if not Screen.objects.filter(code=code).exists():
                self.code = code
        super().save(*args, **kwargs)

    def shown_configs(self):
        """The group's configurations when the screen is in a group, else its own."""
        return (self.group.configs if self.group_id else self.configs).all()

    def shape(self) -> Shape:
        return Shape(self.size, self.orientation)
