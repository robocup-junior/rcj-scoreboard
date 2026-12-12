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

# Rescue Maze map editor victim markers, per the *current* (2026) ruleset
# source (``rcj-rescue-cms-1/models/mazeMap.js`` + ``mapEditor/maze_2026.js``
# + ``maze_editor_modal_2026.html``) -- NOT the older
# ``rcj-rescue-cms-migration`` snapshot, which still shows the retired
# H/S/U letter victims and Red/Yellow/Green tile-color markers.
#
# 2026 replaced H/S/U with Greek-letter victims PHI/PSI/OMEGA and added
# "Cognitive" targets (five colored rings per victim, read as a status).
# The legacy letters/colors remain valid *values* only so an imported older
# CMS export round-trips without data loss; the editor UI no longer offers
# them as placement options (mirrors ``maze_editor_modal_2026.html``, which
# only renders None/PHI/PSI/OMEGA/Cognitive columns).
RESCUE_MAZE_VICTIM_PLACEMENT_TYPES = ["None", "PHI", "PSI", "OMEGA", "Cognitive"]
RESCUE_MAZE_VICTIM_LEGACY_TYPES = ["H", "S", "U", "Red", "Yellow", "Green"]
RESCUE_MAZE_VICTIM_TYPES = RESCUE_MAZE_VICTIM_PLACEMENT_TYPES + RESCUE_MAZE_VICTIM_LEGACY_TYPES
RESCUE_MAZE_VICTIM_EDGES = ["top", "right", "bottom", "left"]
#: The yes/no fields of a Maze tile cell (a victim cannot share a tile with any of them).
RESCUE_MAZE_TILE_FLAGS = ("checkpoint", "black", "speedbump", "blue", "red", "ramp", "steps")

# Cognitive target: five rings, each independently colored. Colors carry a
# point value; the sum over all five rings is the victim's status --
# 2 = Harmed, 1 = Stable, 0 = Unharmed, anything else = Dummy (source:
# ``helper/mazeMapPDF.js`` ``getVictimStatus`` / ``scoreCalculatorRules/2026.js``
# ``getCognitiveStatus``).
RESCUE_MAZE_COGNITIVE_RING_COLORS = ["K", "R", "Y", "G", "B"]
RESCUE_MAZE_COGNITIVE_RING_KEYS = ["ring1", "ring2", "ring3", "ring4", "ring5"]
RESCUE_MAZE_COGNITIVE_COLOR_VALUES = {"K": -2, "R": -1, "Y": 0, "G": 1, "B": 2}
RESCUE_MAZE_COGNITIVE_STATUS_BY_TOTAL = {2: "harmed", 1: "stable", 0: "unharmed"}
RESCUE_MAZE_COGNITIVE_STATUS_DUMMY = "dummy"

# Rescue Maze league type gates ramp/steps/blue-tile placement AND victim
# placement (letter victims + Cognitive targets): the "entry" (Rescue Maze
# Entry) league drops both the elevated-terrain elements and the victim
# placement UI that the "standard" league uses (source: ``mazeMap.js``
# pre-save leagueType check + ``maze_editor_modal_2026.html``'s
# ``ng-if="leagueType == 'standard'"`` gate around the whole victim table).
RESCUE_MAZE_LEAGUE_TYPE_STANDARD = "standard"
RESCUE_MAZE_LEAGUE_TYPE_ENTRY = "entry"
RESCUE_MAZE_LEAGUE_TYPE_CHOICES = [
    (RESCUE_MAZE_LEAGUE_TYPE_STANDARD, "Standard"),
    (RESCUE_MAZE_LEAGUE_TYPE_ENTRY, "Entry"),
]
