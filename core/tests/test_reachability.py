"""Every screen a role may open is reachable from the navigation for that role (W3-R2, DW7-L58 d).

Extends ``test_role_link_crawl.py`` (which proves no link leads to a refusal) with the opposite
direction: a screen that the access matrix lets a caller open must be reachable by clicking from
the tournament dashboard (depth 3). A screen that is only reachable by typing its URL is a
"DB-only" feature of the navigation (DBONLY.md section d) and fails here, naming the route and
the caller.

Inputs, all reused from ``test_access_matrix.py``: ``CALLERS``, ``build_world``, the route
walk and ``expected_outcome``. Only tournament-mounted GET routes are compared; root-mounted
routes (login, join, shortlinks, ...) are outside the dashboard crawl by definition.

Three explicit lists, all keyed by route name, are the only ways a route escapes:

* ``UNLINKED``: the route is not a screen that a menu should offer (token pages, APIs, exports,
  data feeds, legacy redirects, pages opened only by a mail or a QR code, ...), each with its
  reason. Growing it needs the user's OK (plan section 0 and W3-R2).
* ``UNLINKED_FOR_CALLERS``: like ``UNLINKED`` but for named callers only, for a decided "no link"
  (GAP-league_list c).
* ``KNOWN_GAPS``: a screen that should be reachable and is not yet. Each names the ledger row
  and the wave-3 task that links it. The test reports them as expected failures (xfail), and it
  fails as soon as a gap is closed, so the entry must be deleted then.
"""

from __future__ import annotations

import re
from collections import deque
from urllib.parse import urlsplit

import pytest
from django.urls import Resolver404, resolve

from core.roles import Sport
from core.tests.factories import StageEntryFactory, StageFactory
from core.tests.test_access_matrix import (
    CALLERS,
    TOURNAMENT_ROUTES,
    Outcome,
    build_world,
    expected_outcome,
    new_client,
    route_kwargs,
    send,
    url_for,
)
from soccer.fixtures import generate_swiss_round
from soccer.models import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS
from soccer.tests.factories import (
    MatchFactory,
    SoccerStageConfigFactory,
    feed_cut,
    report_match,
)

pytestmark = pytest.mark.django_db

SOCCER, RESCUE = Sport.SOCCER.value, Sport.RESCUE.value

_LINK = re.compile(r"""(?:href|data-href)=["']([^"'#]+)""")
# Never requested while crawling (they act or download), but still counted as "linked".
_NO_FETCH = re.compile(r"logout|/export|\.csv|/download|/print|/ics")
_DEPTH = 3
HOME = "/"
_MAX_REQUESTS = 2500


# ---------------------------------------------------------------------------
# The exemptions
# ---------------------------------------------------------------------------

# route name -> why it is not a screen to link to. Growing this needs the user's OK.
UNLINKED: dict[str, str] = {
    "rescue:stage_map_export": ("export: downloads the map list"),
    "rescue:stage_ranking_print": (
        "print view: a plain print layout, opened by the browser's print button"
    ),
    "documents:answer_image": (
        "API: serves one image of an online-form answer to the rich-text editor "
        "(documents/urls.py), fetched by the editor script"
    ),
    "documents:files": (
        "data feed: the Cabinet picker behind the description editor's 'Attach file' "
        "(documents/items.py ItemFilesView), fetched by the editor script"
    ),
    "documents:import_teams": (
        "data feed: the teams JSON behind a choice question's 'Import teams' dialog "
        "(templates/documents/_block_builder.html data-import-teams-url)"
    ),
    "documents:review_file": (
        "file download: linked from the review form's file questions once a submission "
        "answers one (templates/documents/_review_submission_blocks.html:11)"
    ),
    "documents:review_save": (
        "API: saves one score or comment of the review page, fetched by static/js/review_form.js "
        "(user OK 2026-11-13)"
    ),
    "documents:review_submit": (
        "API: submits the review, fetched by static/js/review_form.js (user OK 2026-11-13)"
    ),
    "portal:answer_file": (
        "file download: linked from the team's document page per uploaded file "
        "(templates/portal/document.html; user OK 2026-11-13)"
    ),
    "portal:cabinet_file": (
        "file download: linked from the team's Files page per file (templates/portal/files.html)"
    ),
    "tournament:calendar_data": ("data feed: JSON for the calendar component"),
    "tournament:calendar_marks": (
        "data feed: JSON of the painted hours for the calendar component"
    ),
    "tournament:calendar_publish_preview": (
        "data feed: the Publish pop-up's preview, fetched by the calendar script"
    ),
    "tournament:calendar_reminders": (
        "data feed: the Reminders panel's JSON, fetched by the calendar script"
    ),
    "tournament:audience_preview": (
        "data feed: the audience tree's live count, fetched by the compose and event forms"
    ),
    "soccer:match_entry_row": ("data feed: one result-entry row, fetched by the results page"),
    "tournament:setup_reminders": (
        "API: JSON behind the reminder editor (DBONLY.md (d): 'Intended')"
    ),
    # Added by W3-GAPS (triage of the sweep row DW7-L58); each needs the user's OK like the rest.
    "tournament:stage_continue_checks": (
        "data feed: JSON of what Continue lists, fetched by the fixtures page script "
        "(templates/stage_entry/_fixtures_page.html:6-7)"
    ),
    "tournament:referee_conflict_create": (
        "form action: the referee page's 'Add conflicts' form posts here "
        "(templates/referee/_page_extras.html:77); a GET is only where errors render"
    ),
    "soccer:advance_report": (
        "landing page after the Advance action's POST (soccer/views/advance.py:397, 506)"
    ),
    "soccer:advance_placement": (
        "step after the Advance action: opened by its POST (soccer/views/advance.py:113, 621) "
        "and by the report's 'Schedule these matches' (templates/soccer/advance/report.html:62)"
    ),
    "soccer:stage_rest_clashes": (
        "follow-up of Schedule automatically: opened by the result report's Resolve button "
        "(templates/stage/autoplace_report.html:90)"
    ),
    "soccer:inspection_surplus_robots": (
        "follow-up of saving an inspection profile that leaves robots above it: flash message "
        "and redirect (soccer/views/inspection.py:144)"
    ),
    "tournament:stage_series": (
        "wizard step page: the Setup wizard's Continue/Back buttons post to setup_move, which "
        "redirects here (core/wizard.py:118); later stages are added on the League page"
    ),
}

# (route name, sport) -> why that sport's variant of an otherwise linked page has no link.
UNLINKED_FOR_SPORT: dict[tuple[str, str], str] = {
    ("tournament:stage_unfreeze", RESCUE): (
        "a Rescue stage never locks its team list (only generated soccer fixtures do), so there "
        "is nothing to unlock"
    ),
    ("tournament:stage_create_next", RESCUE): (
        "the 'next stage' form builds a soccer stage plan; Rescue stages are added with "
        "'+ New Rescue stage' (templates/rescue/league.html:12)"
    ),
}


# route name -> (the test ids it is exempt for, the decision). Unlike ``UNLINKED`` this hides the
# route for the named callers only, so a staff gap on the same route still fails.
UNLINKED_FOR_CALLERS: dict[str, tuple[tuple[str, ...], str]] = {
    "tournament:league_list": (
        (
            "anon-public",
            "inactive_host-public",
            "inactive_superuser-public",
            "viewer-private",
            "viewer-public",
            "referee-private",
            "referee-public",
            "foreign_admin-private",
            "foreign_admin-public",
            "assigned_referee-private",
            "assigned_referee-public",
        ),
        "GAP-league_list c (user, 2026-11-07): for visitors and non-staff, the Dashboard's "
        "Leagues panel is the list; no link is added",
    ),
    "documents:hub": (
        ("onstage.committee-private", "onstage.committee-public"),
        "the world has no OnStage league, and the sidebar groups (the only link) exist per sport with a league",
    ),
    "documents:ranking": (
        ("onstage.committee-private", "onstage.committee-public"),
        "the world has no OnStage league, and the sidebar groups (the only link) exist per sport with a league",
    ),
    "documents:answers": (
        ("onstage.committee-private", "onstage.committee-public"),
        "the world has no OnStage league, and the sidebar groups (the only link) exist per sport with a league",
    ),
    "documents:reviewers": (
        ("onstage.committee-private", "onstage.committee-public"),
        "the world has no OnStage league, and the sidebar groups (the only link) exist per sport with a league",
    ),
    "documents:submissions": (
        ("onstage.committee-private", "onstage.committee-public"),
        "the world has no OnStage league, and the sidebar groups (the only link) exist per sport with a league",
    ),
    "documents:tournament_types": (
        ("onstage.committee-private", "onstage.committee-public"),
        "the world has no OnStage league, and the sidebar groups (the only link) exist per sport with a league",
    ),
    "cabinet:browse": (
        ("onstage.committee-private", "onstage.committee-public"),
        "the world has no OnStage league, and the sidebar groups (the only link) exist per sport with a league",
    ),
    "soccer:inspection_checklists": (
        ("onstage.committee-private", "onstage.committee-public"),
        "the world has no OnStage league, and the sidebar groups (the only link) exist per sport with a league",
    ),
    "soccer:inspection_checklist_new": (
        ("onstage.committee-private", "onstage.committee-public"),
        "the world has no OnStage league, and the sidebar groups (the only link) exist per sport with a league",
    ),
    "soccer:inspection_checklist_edit": (
        ("onstage.committee-private", "onstage.committee-public"),
        "the world has no OnStage league, and the sidebar groups (the only link) exist per sport with a league",
    ),
    "soccer:inspection_checklist_delete": (
        ("onstage.committee-private", "onstage.committee-public"),
        "the world has no OnStage league, and the sidebar groups (the only link) exist per sport with a league",
    ),
    "tournament:setup_inspection": (
        ("onstage.committee-private", "onstage.committee-public"),
        "the world has no OnStage league, and the sidebar groups (the only link) exist per sport with a league",
    ),
    "tournament:team_event_create": (
        ("onstage.committee-private", "onstage.committee-public"),
        "the world has no OnStage league, and the sidebar groups (the only link) exist per sport with a league",
    ),
}


# route name -> (the test ids "<caller>-<public|private>" it is missing for, ledger row, the
# wave-3 task that links it ("" when none is named yet), why it is unreached today).
# Written from the first full run (2026-11-07). The 34 entries that named the sweep row DW7-L58
# were triaged by W3-GAPS: some became world state (``reach_world``), some moved to ``UNLINKED``,
# and the real gaps got a ledger row of their own, ``GAP-<url name>``
# (2026-11-07/checks/gaps-rows.tsv). Those rows wait for the user's answer on where the link goes.
KNOWN_GAPS: dict[str, tuple[tuple[str, ...], str, str, str]] = {
    "documents:review_team": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "rescue.committee-private",
            "rescue.committee-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "GAP-review-status-open",
        "Task 9",
        "hosts used to reach a team's review from the review queue, which My reviews replaced; "
        "the Status row's Open link (Task 9 of the reviewing plan) brings it back",
    ),
    "rescue:league": (
        (
            "anon-public",
            "assigned_referee-private",
            "assigned_referee-public",
            "foreign_admin-private",
            "foreign_admin-public",
            "inactive_host-public",
            "inactive_superuser-public",
            "referee-private",
            "referee-public",
            "rescue.judge-private",
            "rescue.judge-public",
            "rescue.reviewer-private",
            "rescue.reviewer-public",
            "reviewer_row-private",
            "reviewer_row-public",
            "scorer-private",
            "scorer-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "soccer.inspector-private",
            "soccer.inspector-public",
            "soccer.reviewer-private",
            "soccer.reviewer-public",
            "soccer.scorekeeper-private",
            "soccer.scorekeeper-public",
            "viewer-private",
            "viewer-public",
            "onstage.committee-private",
            "onstage.committee-public",
            "onstage.judge-private",
            "onstage.judge-public",
            "onstage.reviewer-private",
            "onstage.reviewer-public",
        ),
        "GAP-rescue_league",
        "",
        "a Rescue league's landing page (its stages) has no link: the only link is the Cancel button of the new-stage form",
    ),
    "soccer:award_ranking": (
        (
            "anon-public",
            "assigned_referee-private",
            "assigned_referee-public",
            "foreign_admin-private",
            "foreign_admin-public",
            "inactive_host-public",
            "inactive_superuser-public",
            "referee-private",
            "referee-public",
            "rescue.committee-private",
            "rescue.committee-public",
            "rescue.judge-private",
            "rescue.judge-public",
            "rescue.reviewer-private",
            "rescue.reviewer-public",
            "reviewer_row-private",
            "reviewer_row-public",
            "scorer-private",
            "scorer-public",
            "soccer.inspector-private",
            "soccer.inspector-public",
            "soccer.scorekeeper-private",
            "soccer.scorekeeper-public",
            "viewer-private",
            "viewer-public",
            "onstage.committee-private",
            "onstage.committee-public",
            "onstage.judge-private",
            "onstage.judge-public",
            "onstage.reviewer-private",
            "onstage.reviewer-public",
        ),
        "GAP-award_ranking",
        "",
        "the award ranking has links only for hosts (Documents page, award scores page); everyone else who may open it has none",
    ),
    "soccer:league_next_matches": (
        (
            "anon-public",
            "assigned_referee-private",
            "assigned_referee-public",
            "foreign_admin-private",
            "foreign_admin-public",
            "host-private",
            "host-public",
            "inactive_host-public",
            "inactive_superuser-public",
            "referee-private",
            "referee-public",
            "region_admin-private",
            "region_admin-public",
            "rescue.committee-private",
            "rescue.committee-public",
            "rescue.judge-private",
            "rescue.judge-public",
            "rescue.reviewer-private",
            "rescue.reviewer-public",
            "reviewer_row-private",
            "reviewer_row-public",
            "scorer-private",
            "scorer-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "soccer.inspector-private",
            "soccer.inspector-public",
            "soccer.reviewer-private",
            "soccer.reviewer-public",
            "soccer.scorekeeper-private",
            "soccer.scorekeeper-public",
            "superuser-private",
            "superuser-public",
            "viewer-private",
            "viewer-public",
            "onstage.committee-private",
            "onstage.committee-public",
            "onstage.judge-private",
            "onstage.judge-public",
            "onstage.reviewer-private",
            "onstage.reviewer-public",
        ),
        "NV-01 (open)",
        "",
        "per-league display screen; linked from nowhere (DBONLY #7)",
    ),
    "soccer:next_matches": (
        (
            "anon-public",
            "assigned_referee-private",
            "assigned_referee-public",
            "foreign_admin-private",
            "foreign_admin-public",
            "host-private",
            "host-public",
            "inactive_host-public",
            "inactive_superuser-public",
            "referee-private",
            "referee-public",
            "region_admin-private",
            "region_admin-public",
            "rescue.committee-private",
            "rescue.committee-public",
            "rescue.judge-private",
            "rescue.judge-public",
            "rescue.reviewer-private",
            "rescue.reviewer-public",
            "reviewer_row-private",
            "reviewer_row-public",
            "scorer-private",
            "scorer-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "soccer.inspector-private",
            "soccer.inspector-public",
            "soccer.reviewer-private",
            "soccer.reviewer-public",
            "soccer.scorekeeper-private",
            "soccer.scorekeeper-public",
            "superuser-private",
            "superuser-public",
            "viewer-private",
            "viewer-public",
            "onstage.committee-private",
            "onstage.committee-public",
            "onstage.judge-private",
            "onstage.judge-public",
            "onstage.reviewer-private",
            "onstage.reviewer-public",
        ),
        "NV-01 (open)",
        "",
        "display screen for the venue; linked from nowhere (DBONLY #7)",
    ),
    "tournament:calendar_referees": (
        (
            "rescue.committee-private",
            "rescue.committee-public",
            "scorer-private",
            "scorer-public",
            "soccer.scorekeeper-private",
            "soccer.scorekeeper-public",
            "onstage.committee-private",
            "onstage.committee-public",
        ),
        "GAP-calendar_referees",
        "",
        "the referee calendar is linked only from the Referees list's manager buttons; roles with the schedule but not the referee list manager have no link",
    ),
    "tournament:entry_create": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "rescue.committee-private",
            "rescue.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "GAP-entry_list",
        "",
        "Rescue stage team list: reached from the list page, which no Rescue page links (Rescue stages are on the backlog, DW7-L43)",
    ),
    "tournament:entry_delete": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "rescue.committee-private",
            "rescue.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "GAP-entry_list",
        "",
        "Rescue stage team list: reached from the list page, which no Rescue page links",
    ),
    "tournament:entry_list": (
        (
            "anon-public",
            "assigned_referee-private",
            "assigned_referee-public",
            "foreign_admin-private",
            "foreign_admin-public",
            "host-private",
            "host-public",
            "inactive_host-public",
            "inactive_superuser-public",
            "referee-private",
            "referee-public",
            "region_admin-private",
            "region_admin-public",
            "rescue.committee-private",
            "rescue.committee-public",
            "rescue.judge-private",
            "rescue.judge-public",
            "rescue.reviewer-private",
            "rescue.reviewer-public",
            "reviewer_row-private",
            "reviewer_row-public",
            "scorer-private",
            "scorer-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "soccer.inspector-private",
            "soccer.inspector-public",
            "soccer.reviewer-private",
            "soccer.reviewer-public",
            "soccer.scorekeeper-private",
            "soccer.scorekeeper-public",
            "superuser-private",
            "superuser-public",
            "viewer-private",
            "viewer-public",
            "onstage.committee-private",
            "onstage.committee-public",
            "onstage.judge-private",
            "onstage.judge-public",
            "onstage.reviewer-private",
            "onstage.reviewer-public",
        ),
        "GAP-entry_list",
        "",
        "the League page lists a Fixtures/Teams button for Soccer stages only; a Rescue stage's team list has no link",
    ),
    "tournament:entry_populate_from_source": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "rescue.committee-private",
            "rescue.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "GAP-entry_list",
        "",
        "Rescue stage team list: reached from the list page, which no Rescue page links",
    ),
    "tournament:entry_withdraw": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "rescue.committee-private",
            "rescue.committee-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "GAP-entry_withdraw",
        "",
        "Soccer's fixtures page sends Withdraw to the team page instead; the Rescue list page that links this page has no link itself (NEW-WITHDRAW)",
    ),
    "tournament:referee_detail": (
        (
            "anon-public",
            "inactive_host-public",
            "inactive_superuser-public",
            "viewer-private",
            "viewer-public",
            "referee-private",
            "referee-public",
            "foreign_admin-private",
            "foreign_admin-public",
            "assigned_referee-private",
            "assigned_referee-public",
        ),
        "GAP-referee_detail",
        "W3-E9",
        "a visitor or participant may open a referee's page; the Referees entry is staff only now (VA-01) and the names are not links for them; W3-E9 makes referee pages sign-in only (GAP-referee_detail b)",
    ),
    "tournament:referee_matches": (
        (
            "anon-public",
            "inactive_host-public",
            "inactive_superuser-public",
            "viewer-private",
            "viewer-public",
            "referee-private",
            "referee-public",
            "foreign_admin-private",
            "foreign_admin-public",
            "assigned_referee-private",
            "assigned_referee-public",
        ),
        "GAP-referee_detail",
        "W3-E9",
        "a signed-out visitor may open a referee's schedule; it is linked from the referee's page, which they cannot reach",
    ),
    "tournament:field_detail_all": (
        (
            "viewer-private",
            "viewer-public",
            "referee-private",
            "referee-public",
            "foreign_admin-private",
            "foreign_admin-public",
            "assigned_referee-private",
            "assigned_referee-public",
        ),
        "GAP-field_detail_all",
        "",
        "signed-in participants may open a field's page but have no Fields entry (GAP-field_detail_all, open)",
    ),
    "tournament:setup_modules": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "soccer.inspector-private",
            "soccer.inspector-public",
            "superuser-private",
            "superuser-public",
        ),
        "IN-07",
        "W3-C1",
        "wizard-only Modules page; the stray link goes with the redesign",
    ),
    "tournament:team_event_people": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "superuser-private",
            "superuser-public",
        ),
        "GAP-team_event_people",
        "",
        "the 'people running calendar items' page (schedule-email consent) has no link anywhere",
    ),
    "tournament:team_list_all": (
        (
            "anon-public",
            "inactive_host-public",
            "inactive_superuser-public",
            "viewer-private",
            "viewer-public",
            "referee-private",
            "referee-public",
            "foreign_admin-private",
            "foreign_admin-public",
            "assigned_referee-private",
            "assigned_referee-public",
        ),
        "GAP-team_list_all",
        "W3-E7",
        "visitors and non-staff may open the Teams page; the Teams entry is staff only now (VA-01); GAP-team_list_all a puts a Teams button on the Dashboard (W3-E7)",
    ),
}


# ---------------------------------------------------------------------------
# The world: ``build_world`` plus the states that only show some links
# ---------------------------------------------------------------------------


def reach_world(public: bool):
    """``build_world`` plus the states in which a linked page appears (W3-GAPS).

    The shared world (also used by the access matrix) is left alone; these are only added here:

    * (the stages sit in this order: Bracket, Group, the stage Group feeds, Swiss; the League page
      offers "Generate next stage now" only on the last stage)
    * a Swiss stage with round 1 generated (so its team list is locked) and reported, rounds
      left: the fixtures page offers "Next round", the League page "Generate next stage now" and
      "Unlock the team list", and the to-do list offers "Generate round 2" (``stage_next_round``,
      ``stage_next_round_confirm``, ``stage_create_next``, ``stage_unfreeze``);
    * a finished round-robin stage that a later stage takes teams from: the League page's
      "Advance to ..." button (``advance_preview``);
    * an empty single-elimination stage: "Plan the bracket ahead" (``stage_plan_fixtures_confirm``);
    * a message sent today: the "View" button of the outgoing list (``mail_detail``);
    * a soccer document edited after it was made from its template (``documents:reset``);
    * a rubric on each handed-in document, so My reviews lists the teams (``documents:review_team``).
    """
    from django.utils import timezone

    from core.tests.factories import OutboundEmailFactory

    world = build_world(public)
    league = world.league[SOCCER]
    # A document edited after it was made from its template: the hub's "Update from template".
    changed = world.item[SOCCER]
    changed.late_penalty_percent = 7
    changed.save(update_fields=["late_penalty_percent"])
    # A rubric on each handed-in document: My reviews lists a team only when it has questions
    # to score ("Start"/"Continue" on that page is the way to ``documents:review_team``).
    from documents.tests.factories import ReviewBlockFactory, ReviewQuestionFactory

    for document in world.item.values():
        if not document.review_blocks.exists():
            ReviewQuestionFactory(
                review_block=ReviewBlockFactory(league=document.league, document=document)
            )

    # StageFactory's default ``order`` is a per-process sequence that grows with every test the
    # worker has run, so fixed orders (50/60/70) fell behind the world's stages and the Swiss
    # stage was not the last one on a busy worker. Count up from above every existing stage.
    base = max([s.order for s in league.stages.all()] + [0]) + 1
    swiss = StageFactory(league=league, name="Swiss", stage_type=STAGE_TYPE_SWISS, order=base + 20)
    SoccerStageConfigFactory(stage=swiss, swiss_rounds=3)
    for _ in range(4):
        StageEntryFactory(stage=swiss)
    generate_swiss_round(swiss)
    for match in swiss.matches.all():
        report_match(match, 1, 0)

    group = StageFactory(league=league, name="Group", order=base + 10)
    SoccerStageConfigFactory(stage=group)
    for seed in (1, 2):
        StageEntryFactory(stage=group, seed=seed)
    report_match(MatchFactory(stage=group), 2, 1)
    feed_cut(group, 1)

    bracket = StageFactory(
        league=league, name="Bracket", stage_type=STAGE_TYPE_SINGLE_ELIM, order=base
    )
    SoccerStageConfigFactory(stage=bracket)

    OutboundEmailFactory(
        tournament=world.tournament, team=world.team[SOCCER], status="sent", sent_at=timezone.now()
    )
    return world


# ---------------------------------------------------------------------------
# The crawl
# ---------------------------------------------------------------------------


def _key(path: str, sports_by_abbrev: dict[str, str]):
    """``(route name, sport)`` of a path, or None when it is not a known route."""
    try:
        match = resolve(path)
    except Resolver404:
        return None
    kwargs = match.kwargs
    sport = sports_by_abbrev.get(kwargs.get("abbrev")) or kwargs.get("sport")
    if match.view_name == "cabinet:sport":
        sport = None  # one screen for every sport (the matrix lists it without a sport)
    return match.view_name, sport


def _crawl(client, world, sports_by_abbrev):
    """Breadth-first from the dashboard: the set of ``(route name, sport)`` linked, and fetched."""
    prefix = f"/t/{world.tournament.slug}/"
    start = prefix
    queue = deque([(start, 0)])
    seen = {start}
    linked: set = set()
    requests = 0
    while queue and requests < _MAX_REQUESTS:
        path, depth = queue.popleft()
        requests += 1
        response = send(client, "get", path)  # closes file streams, rolls back
        if depth == 0 and (key := _key(path, sports_by_abbrev)):
            linked.add(key)  # the dashboard is where everyone starts
        if depth >= _DEPTH or response.status_code != 200:
            continue
        if not response.get("Content-Type", "").startswith("text/html"):
            continue
        for href in _LINK.findall(response.content.decode()):
            parts = urlsplit(href)
            target = parts.path
            # The sport tools of the sidebar open a page through ``?sport=``: that is a
            # different screen (the Cabinet's "All <sport> teams" card), so it is followed.
            fetch = f"{target}?{parts.query}" if "sport=" in parts.query else target
            # "Home" is in everyone's sidebar; the tournament pages it lists (an assigned
            # referee's own matches) are two clicks from the dashboard.
            if target == HOME:
                if depth == 0 and HOME not in seen:
                    seen.add(HOME)
                    queue.append((HOME, 1))
                continue
            if not target.startswith(prefix):
                continue
            if key := _key(target, sports_by_abbrev):
                linked.add(key)
            if fetch in seen or _NO_FETCH.search(target):
                continue
            seen.add(fetch)
            queue.append((fetch, depth + 1))
    return linked


def _expected_screens(world, caller, kind, public, sports_by_abbrev):
    """``(route name, sport) -> label`` for each GET page the matrix lets ``caller`` open."""
    client = new_client(kind, world)
    wanted = {}
    for route in TOURNAMENT_ROUTES:
        if route.view is not None and not hasattr(route.view, "get"):
            continue
        for sport in route.sports:
            if (
                expected_outcome(route, caller, "GET", public=public, sport=sport, world=world)
                is not Outcome.ALLOW
            ):
                continue
            url = url_for(route, route_kwargs(route, world, sport))
            response = send(client, "get", url)
            # POST-only views answer GET with 405; anything refused is the matrix test's job.
            if response.status_code in (403, 404, 405):
                continue
            # A redirect is not a screen: the page it lands on is checked in its own right.
            if 300 <= response.status_code < 400:
                continue
            wanted[(route.name, route_sport(route, sport))] = f"{route.label} [{sport or '-'}]"
    return wanted


def route_sport(route, sport):
    return sport if ("abbrev" in route.kwarg_names or "sport" in route.kwarg_names) else None


@pytest.mark.parametrize("public", [True, False], ids=["public", "private"])
@pytest.mark.parametrize("kind", list(CALLERS))
def test_every_screen_a_role_may_open_is_linked_for_that_role(kind, public, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    world = reach_world(public)
    caller = CALLERS[kind]
    sports_by_abbrev = {league.abbrev: sport for sport, league in world.league.items()}

    wanted = _expected_screens(world, caller, kind, public, sports_by_abbrev)
    linked = _crawl(new_client(kind, world), world, sports_by_abbrev)

    test_id = f"{kind}-{'public' if public else 'private'}"

    def known(name):
        return name in KNOWN_GAPS and test_id in KNOWN_GAPS[name][0]

    missing = {key: label for key, label in wanted.items() if key not in linked}
    missing = {k: v for k, v in missing.items() if k[0] not in UNLINKED}
    missing = {k: v for k, v in missing.items() if k not in UNLINKED_FOR_SPORT}
    missing = {
        k: v
        for k, v in missing.items()
        if not (k[0] in UNLINKED_FOR_CALLERS and test_id in UNLINKED_FOR_CALLERS[k[0]][0])
    }
    unexpected = {k: v for k, v in missing.items() if not known(k[0])}
    closed = sorted(
        name
        for name in KNOWN_GAPS
        if known(name)
        and any(k[0] == name for k in wanted)
        and not any(k[0] == name for k in missing)
    )
    problems = [
        f"{label} is allowed for {kind} but no link on the way from the dashboard leads there"
        for label in unexpected.values()
    ]
    problems += [
        f"KNOWN_GAPS entry now reachable, delete it: {name} ({test_id})" for name in closed
    ]
    assert not problems, "\n" + "\n".join(sorted(problems))

    if present := sorted({k[0] for k in missing}):
        pytest.xfail(
            "expected failures (KNOWN_GAPS): "
            + "; ".join(
                f"{n} ({KNOWN_GAPS[n][1]} {KNOWN_GAPS[n][2]})".replace("  ", " ") for n in present
            )
        )
