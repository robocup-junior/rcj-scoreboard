"""Deterministic stage provisioning for a newly created Rescue league.

A Rescue league is not an arbitrary bag of stages the host assembles by
hand: the source CMS's own catalogue (`leagues.json`) is exactly five
leagues (Line, Line Entry, Maze, Maze Entry, Simulation/Erebus), each
tied to precisely one run discipline. `core.forms.LeagueForm` requires a
`League.RescueSubleague` choice whenever `league_type == RESCUE`; this
module turns that choice into the two stages every such league actually
needs, right when the league is created, instead of leaving a host to
figure out "which stage types do I add" by hand (and, before this,
being free to add Line *and* Maze *and* three Simulation stages to the
same league -- a shape the source's league/discipline coupling never
allowed).

Scope: provisioning only. Stage CRUD itself (`RescueStageCreateView` and
friends) is unchanged -- a host can still add further stages by hand
(e.g. a second Simulation heat, a practice stage) after the deterministic
two are created.
"""

from core.models import League, Stage
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_MAZE,
    RESCUE_STAGE_TYPE_SIMULATION,
    RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
)

#: The run-stage type each subleague provisions its "Main competition"
#: stage as. Line/Line Entry and Maze/Maze Entry share a stage type --
#: the Entry/Standard distinction is ruleset data (map editor victim
#: placement, etc.), not a different stage type.
SUBLEAGUE_STAGE_TYPES = {
    League.RescueSubleague.LINE: RESCUE_STAGE_TYPE_LINE,
    League.RescueSubleague.LINE_ENTRY: RESCUE_STAGE_TYPE_LINE,
    League.RescueSubleague.MAZE: RESCUE_STAGE_TYPE_MAZE,
    League.RescueSubleague.MAZE_ENTRY: RESCUE_STAGE_TYPE_MAZE,
    League.RescueSubleague.SIMULATION: RESCUE_STAGE_TYPE_SIMULATION,
}

#: Matches `rescue.management.commands.import_cms._STAGE_NAME` -- same
#: canonical name for the same concept on both the manual-creation and
#: CMS-import paths.
MAIN_STAGE_NAME = "Main competition"
TECHNICAL_CHALLENGE_STAGE_NAME = "Technical Challenge"


def provision_default_stages(league):
    """Create the deterministic Main competition + Technical Challenge
    stages for `league` (must have `league_type == RESCUE` and a
    `rescue_subleague` already set). Idempotent per stage name so a
    caller can safely retry without duplicating rows.

    Caller's responsibility: wrap in the same transaction as the
    league's own creation (mirrors every other post-save provisioning
    step in this codebase, e.g. `StageForm.apply_config`).
    """
    stage_type = SUBLEAGUE_STAGE_TYPES[league.rescue_subleague]
    Stage.objects.get_or_create(
        league=league,
        name=MAIN_STAGE_NAME,
        defaults={
            "league_app": RESCUE_APP_LABEL,
            "stage_type": stage_type,
            "order": 1,
        },
    )
    Stage.objects.get_or_create(
        league=league,
        name=TECHNICAL_CHALLENGE_STAGE_NAME,
        defaults={
            "league_app": RESCUE_APP_LABEL,
            "stage_type": RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
            "order": 2,
        },
    )
