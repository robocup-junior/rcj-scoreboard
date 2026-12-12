"""Constants for the Rescue league app integration."""

RESCUE_APP_LABEL = "rescue"

RESCUE_STAGE_TYPE_LINE = "line"
RESCUE_STAGE_TYPE_MAZE = "maze"
RESCUE_STAGE_TYPE_SIMULATION = "simulation"
RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE = "technical_challenge"

RESCUE_STAGE_TYPE_CHOICES = [
    (RESCUE_STAGE_TYPE_LINE, "Rescue Line"),
    (RESCUE_STAGE_TYPE_MAZE, "Rescue Maze"),
    (RESCUE_STAGE_TYPE_SIMULATION, "Rescue Simulation"),
    (RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE, "Technical challenge"),
]

RESCUE_STAGE_TYPE_LABELS = dict(RESCUE_STAGE_TYPE_CHOICES)

# Rescue Maze league type gates ramp/steps/blue-tile placement AND victim
# placement: the "entry" (Rescue Maze Entry) league drops both the
# elevated-terrain elements and the victims that the "standard" league uses.
RESCUE_MAZE_LEAGUE_TYPE_STANDARD = "standard"
RESCUE_MAZE_LEAGUE_TYPE_ENTRY = "entry"
RESCUE_MAZE_LEAGUE_TYPE_CHOICES = [
    (RESCUE_MAZE_LEAGUE_TYPE_STANDARD, "Standard"),
    (RESCUE_MAZE_LEAGUE_TYPE_ENTRY, "Entry"),
]
