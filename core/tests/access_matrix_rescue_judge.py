"""The access matrix's policy for the Rescue judge screens: the designer, its data view and the judge pages of a run."""

from __future__ import annotations

from core.roles import Cap
from core.tests.access_matrix_rules import CapabilityRule

#: The url names after ``stage_run_judge_`` (a name split here is not a list for ruff).
JUDGE_PAGES = (
    "start scoring review map_png team_photo robot_photo draft preview "
    "advance no_show sign unsign_captain submit"
)

RESCUE_JUDGE_CAPABILITIES = {
    "rescue:stage_judge_screen": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_judge_screen_data": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    # The judge pages of a Line or Maze run (the seated judge gets in too: judge_views tests).
    **{
        f"rescue:stage_run_judge_{name}": CapabilityRule(Cap.RESULTS_ENTER, "league")
        for name in JUDGE_PAGES.split()
    },
    "rescue:stage_run_reopen": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_run_judge": CapabilityRule(Cap.RESULTS_ENTER, "league"),
}
