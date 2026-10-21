"""Deterministic provisioning for a newly created Rescue league.

A Rescue league is not an arbitrary bag of stages the host assembles by
hand: the source CMS's own catalogue (`leagues.json`) is exactly five
leagues (Line, Line Entry, Maze, Maze Entry, Simulation/Erebus), each
tied to precisely one run discipline. Creating a Rescue league records
that choice in `RescueLeagueConfig` and provisions the two stages every
such league needs (Main competition + Technical Challenge).

The subleague is fixed at creation: changing it later would leave the
provisioned stages, maps and runs on the old discipline, so the league
forms refuse it after creation.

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

#: Same canonical name on the manual-creation and CMS-import paths.
MAIN_STAGE_NAME = "Main competition"
TECHNICAL_CHALLENGE_STAGE_NAME = "Technical Challenge"


def provision_rescue_league(league, subleague):
    """Record `subleague` for the Rescue `league` and create its Main
    competition + Technical Challenge stages. Idempotent: the config and
    each stage are keyed so a retry creates no duplicates. Raises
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
    Stage.objects.get_or_create(
        league=league,
        name=TECHNICAL_CHALLENGE_STAGE_NAME,
        defaults={
            "league_app": RESCUE_APP_LABEL,
            "stage_type": RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
            "order": 2,
        },
    )
    # Rescue-wide and sub-league reviewer grants cover leagues created later.
    from rescue.documents import sync_reviewer_rows

    sync_reviewer_rows(league.tournament)
    return config
