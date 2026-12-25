"""Provisioning of a newly created Rescue league.

A Rescue league plays exactly one discipline (its subleague: Line, Line Entry, Maze, Maze Entry or
Simulation), fixed at creation: changing it later would leave the provisioned stages, maps and runs
on the old discipline, so the league forms refuse it. Creating a league records the choice in
`RescueLeagueConfig` and provisions its Main competition stage. A host adds further stages by hand
(the league page offers `ADDABLE_STAGES`, the form any Rescue stage type).
"""

from core.models import League, Stage
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_MAZE,
    RESCUE_STAGE_TYPE_SIMULATION,
    RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
)
from rescue.models import RescueLeagueConfig

Subleague = RescueLeagueConfig.Subleague

#: The run-stage type each subleague provisions its "Main competition"
#: stage as. Line/Line Entry and Maze/Maze Entry share a stage type --
#: the Entry/Standard distinction is ruleset data (map editor victim
#: placement, etc.), not a different stage type.
SUBLEAGUE_STAGE_TYPES = {
    Subleague.LINE: RESCUE_STAGE_TYPE_LINE,
    Subleague.LINE_ENTRY: RESCUE_STAGE_TYPE_LINE,
    Subleague.MAZE: RESCUE_STAGE_TYPE_MAZE,
    Subleague.MAZE_ENTRY: RESCUE_STAGE_TYPE_MAZE,
    Subleague.SIMULATION: RESCUE_STAGE_TYPE_SIMULATION,
}

MAIN_STAGE_NAME = "Main competition"
TECHNICAL_CHALLENGE_STAGE_NAME = "Technical Challenge"
#: The stages the league page's add-stage menu creates in one click: (stage type, base name).
#: A league may have several of each; the menu numbers the next one.
#: shortcut: no SuperTeam Challenge stage type exists yet; add it here once it does.
ADDABLE_STAGES = ((RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE, TECHNICAL_CHALLENGE_STAGE_NAME),)


def provision_rescue_league(league, subleague):
    """Record `subleague` for the Rescue `league` and create its Main
    competition stage. Idempotent: the config and the stage are keyed so a
    retry creates no duplicates. Raises
    `ValueError` if the league is not Rescue or already has a different
    subleague -- the subleague is immutable once set.

    Caller's responsibility: wrap in the same transaction as the
    league's own creation.
    """
    if league.league_type != League.Type.RESCUE:
        raise ValueError(f"League {league.pk} is {league.league_type!r}, not rescue.")
    stage_type = SUBLEAGUE_STAGE_TYPES[subleague]
    config, _ = RescueLeagueConfig.objects.get_or_create(
        league=league, defaults={"subleague": subleague}
    )
    if config.subleague != subleague:
        raise ValueError(
            f"League {league.pk} is already {config.subleague!r}; the subleague cannot change."
        )
    Stage.objects.get_or_create(
        league=league,
        name=MAIN_STAGE_NAME,
        defaults={"league_app": RESCUE_APP_LABEL, "stage_type": stage_type, "order": 1},
    )
    return config
