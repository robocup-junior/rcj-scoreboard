"""The access matrix's policy for the Rescue judge screens: the designer, its data view and the judge pages of a run."""

from __future__ import annotations

from core.roles import Cap
from core.tests.access_matrix_declarations.vocabulary import G_SITE_ADMIN, CapabilityRule

#: The url names after ``stage_run_judge_`` (a name split here is not a list for ruff).
JUDGE_PAGES = (
    "start scoring review map_png team_photo robot_photo draft preview "
    "advance no_show sign unsign_captain submit"
)

CAPABILITIES = {
    "rescue:stage_judge_screen": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_judge_screen_data": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    # The judge pages of a Line or Maze run (the seated judge gets in too: judge_views tests).
    **{
        f"rescue:stage_run_judge_{name}": CapabilityRule(Cap.RESULTS_ENTER, "league")
        for name in JUDGE_PAGES.split()
    },
    "rescue:stage_run_reopen": CapabilityRule(Cap.LEAGUE_CONFIGURE, "league"),
    "rescue:stage_run_judge": CapabilityRule(Cap.RESULTS_ENTER, "league"),
    "rescue:stage_run_judge_maze": CapabilityRule(
        Cap.RESULTS_ENTER, "league"
    ),  # redirects to the Start page
}

GLOBAL = {
    "rescue_judge_templates:library": G_SITE_ADMIN,  # the site judge screen template library
    "rescue_judge_templates:library_edit": G_SITE_ADMIN,
    "rescue_judge_templates:library_edit_data": G_SITE_ADMIN,
    "rescue_judge_templates:library_copy": G_SITE_ADMIN,
}
