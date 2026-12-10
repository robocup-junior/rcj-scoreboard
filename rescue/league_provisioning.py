"""Deterministic provisioning for a newly created Rescue league.

A Rescue league is not an arbitrary bag of stages the host assembles by
hand: the source CMS's own catalogue (`leagues.json`) is exactly five
leagues (Line, Line Entry, Maze, Maze Entry, Simulation/Erebus), each
tied to precisely one run discipline. Creating a Rescue league records
that choice in `RescueLeagueConfig` and provisions its Main competition
stage; a Line or Maze league's stage gets its ranking config (the mean of
the normalized best 7, `rescue.ranking.default_config`). Technical
Challenges (any number) are added from the league page.

The subleague is fixed at creation: changing it later would leave the
provisioned stages, maps and runs on the old discipline, so the league
forms refuse it after creation.

Scope: provisioning only. Stage CRUD itself (`RescueStageCreateView` and
friends) is unchanged -- a host adds further stages by hand (the league
page offers `ADDABLE_STAGES`, the form any Rescue stage type).
"""

from core.models import League, Stage
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_MAZE,
    RESCUE_STAGE_TYPE_SIMULATION,
    RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
)
from rescue.models import RescueLeagueConfig, RescueRankingConfig
from rescue.ranking import MEAN_DEFAULT_STAGE_TYPES, default_config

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
#: The stages the league page's add-stage menu creates in one click: (stage type, base name).
#: A league may have several of each; ``free_stage_name`` numbers the next one.
#: shortcut: no SuperTeam Challenge stage type exists yet; add it here once it does.
ADDABLE_STAGES = ((RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE, TECHNICAL_CHALLENGE_STAGE_NAME),)


def free_stage_name(name: str, taken) -> str:
    """``name``, else ``name 2``, ``name 3``, ...: the first that is not in ``taken``."""
    candidate, n = name, 1
    while candidate in taken:
        n += 1
        candidate = f"{name} {n}"
    return candidate


def provision_rescue_league(league, subleague):
    """Record `subleague` for the Rescue `league` and create its Main
    competition stage, with its ranking config in Line and Maze leagues.
    Idempotent: the configs and the stage are keyed so a retry creates no
    duplicates. Raises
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
    main, _ = Stage.objects.get_or_create(
        league=league,
        name=MAIN_STAGE_NAME,
        defaults={"league_app": RESCUE_APP_LABEL, "stage_type": stage_type, "order": 1},
    )
    if main.stage_type in MEAN_DEFAULT_STAGE_TYPES:
        default = default_config(main)
        RescueRankingConfig.objects.get_or_create(
            stage=main, defaults={"count_mode": default.count_mode, "best_n": default.best_n}
        )
    return config
