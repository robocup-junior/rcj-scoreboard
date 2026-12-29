"""Constants for the Rescue league app integration."""

from django.utils.translation import gettext_lazy as _

RESCUE_APP_LABEL = "rescue"

RESCUE_STAGE_TYPE_LINE = "line"
RESCUE_STAGE_TYPE_MAZE = "maze"
RESCUE_STAGE_TYPE_SIMULATION = "simulation"
RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE = "technical_challenge"

RESCUE_STAGE_TYPE_CHOICES = [
    (RESCUE_STAGE_TYPE_LINE, "Rescue Line"),  # not translated
    (RESCUE_STAGE_TYPE_MAZE, "Rescue Maze"),  # not translated
    (RESCUE_STAGE_TYPE_SIMULATION, "Rescue Simulation"),  # not translated
    (RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE, _("Technical challenge")),
]

RESCUE_STAGE_TYPE_LABELS = dict(RESCUE_STAGE_TYPE_CHOICES)

# A Rescue map's league type (Maze and Line alike). Maze: the "entry" league drops the
# elevated-terrain elements and the victims that the "standard" league uses. Line (D104): the
# "entry" league's run ends in the evacuation zone, no line follows it.
RESCUE_LEAGUE_TYPE_STANDARD = "standard"
RESCUE_LEAGUE_TYPE_ENTRY = "entry"
RESCUE_LEAGUE_TYPE_CHOICES = [
    (RESCUE_LEAGUE_TYPE_STANDARD, "Standard"),  # not translated
    (RESCUE_LEAGUE_TYPE_ENTRY, "Entry"),  # not translated
]
