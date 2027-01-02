"""Every screen a role may open is reachable from the navigation for that role (W3-R2, DW7-L58 d).

Extends ``test_role_link_crawl.py`` (which proves no link leads to a refusal) with the opposite
direction: a screen that the access matrix lets a caller open must be reachable by clicking from
the tournament dashboard (depth 3, then inside a linked Rescue map and its tabs).
A screen that is only reachable by typing its URL is a
"DB-only" feature of the navigation (DBONLY.md section d) and fails here, naming the route and
the caller.

Inputs, all reused from the access matrix (``access_matrix_helpers.py``): ``CALLERS``,
``build_world``, the route walk and ``expected_outcome``. Only tournament-mounted GET routes are
compared; root-mounted routes (login, join, shortlinks, ...) are outside the dashboard crawl by
definition.

Three explicit lists, all keyed by route name, are the only ways a route escapes:

* ``UNLINKED``: the route is not a screen that a menu should offer (token pages, APIs, exports,
  data feeds, legacy redirects, pages opened only by a mail or a QR code, ...), each with its
  reason. Growing it needs the user's OK (plan section 0 and W3-R2).
* ``UNLINKED_FOR_CALLERS``: like ``UNLINKED`` but for named callers only, for a decided "no link".
* ``KNOWN_GAPS``: a screen that should be reachable and is not yet. Each names the ledger row
  and the wave-3 task that links it. The test reports them as expected failures (xfail), and it
  fails as soon as a gap is closed, so the entry must be deleted then.
"""

from __future__ import annotations

import datetime
import json
import re
from collections import deque
from urllib.parse import urlsplit

import pytest
from django.urls import Resolver404, resolve

from core.roles import Sport
from core.tests.access_matrix_declarations import Outcome
from core.tests.access_matrix_helpers import (
    CALLERS,
    TOURNAMENT_ROUTES,
    build_world,
    expected_outcome,
    new_client,
    route_kwargs,
    send,
    url_for,
)
from core.tests.factories import StageEntryFactory, StageFactory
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

# Check course polls the saved ticks through data-tick-url (rescue_course_check.js).
_LINK = re.compile(r"""(?:href|data-href|data-tick-url)=["']([^"'#]+)""")
_MAP_PAGE = re.compile(r"(.*/rescue/maps/\d+/)(?:edit|check|tiles|element-types)/$")
_CALENDAR = re.compile(r'<script id="cal-data"[^>]*>(.*?)</script>', re.DOTALL)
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
    "soccer:live_scores": (
        "data feed: the live scores as JSON, fetched by static/js/live_scores.js when a page "
        "has no WebSocket"
    ),
    "soccer:field_overlay": (
        "OBS browser source: the Displays page lists it per soccer field with Copy link and Open "
        "(templates/screens/list.html)"
    ),
    "tournament:applications_form_preview": "shown in the frame on the Form tab, not a page of its own",
    "tournament:contact": "redirect to the contact page, for links in e-mails already sent",
    "tournament:volunteer_ask": "redirect to the contact page, for bookmarks",
    "tournament:saved_screen": (
        "a TV's own address: the Displays page lists it with Copy link, for the TV, and Open, "
        "for a look at it"
    ),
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
    "documents:add_files": (
        "data feed: the Cabinet picker of the Add document editor's 'Attach file' "
        "(documents/items.py DocumentAddFilesView), fetched by the editor script; "
        "approved by @Zaupi"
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
    "tournament:artwork_file": (
        "file download: linked once artwork is uploaded, from the Badges page per badge kind "
        "(templates/badges/setup.html) and the standings export's saved sheet "
        "(templates/standings_pdf/export.html)"
    ),
    "portal:cabinet_file": (
        "file download: linked from the team's Files page per file (templates/portal/files.html)"
    ),
    **{
        f"rescue:stage_run_judge_{name}": (
            "image of the judge pages: its URL is in the page's JSON bundle and the script shows it"
        )
        for name in ("team_photo", "robot_photo")
    },
    "tournament:calendar_data": ("data feed: JSON for the calendar component"),
    "tournament:public_calendar": (
        "data feed: JSON of the read-only calendar on the dashboard and league page "
        "(core/calendar/public.py public_data), fetched by the calendar script"
    ),
    "portal:calendar_data": (
        "data feed: JSON of the read-only calendar on the team portal's Overview "
        "(core/calendar/public.py team_data), fetched by the calendar script"
    ),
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
    "soccer:advance_report": (
        "landing page after the Advance action's POST (soccer/views/advance.py:397, 506)"
    ),
    "soccer:advance_placement": (
        "step after the Advance action: opened by its POST (soccer/views/advance.py:113, 621) "
        "and by the report's 'Schedule these matches' (templates/soccer/advance/report.html:62)"
    ),
    "soccer:stage_rest_clashes": (
        "follow-up of Schedule automatically and of a clash: opened by the result report's "
        "Resolve button (templates/stage/autoplace_report.html) and by the Resolve of the "
        "clash notices and their to-do (templates/components/clash_notice.html), which only "
        "show while a team's matches clash; no permanent menu entry (SSC-024)"
    ),
}

# (route name, sport) -> why that sport's variant of an otherwise linked page has no link.
UNLINKED_FOR_SPORT: dict[tuple[str, str], str] = {
    ("tournament:stage_unfreeze", RESCUE): (
        "a Rescue stage never locks its team list (only generated soccer fixtures do), so there "
        "is nothing to unlock"
    ),
}


# Callers below the committee with a staff role: the Dashboard's "Your tasks here" panel.
_BELOW_COMMITTEE_STAFF = tuple(
    f"{caller}-{world}"
    for caller in (
        # Soccer committee but a Rescue judge: below the committee in Rescue leagues.
        "scorer",
        "rescue.judge",
        "rescue.inspector",
        "rescue.interviewer",
        "rescue.reviewer",
        "soccer.inspector",
        "soccer.interviewer",
        "soccer.reviewer",
        "onstage.judge",
        "onstage.reviewer",
        "reviewer_row",
    )
    for world in ("public", "private")
)
# Everyone who gets the public league page (visitors and people below the committee).
_PUBLIC_LEAGUE_CALLERS = (
    "anon-public",
    "inactive_host-public",
    "inactive_superuser-public",
    "foreign_admin-public",
    "viewer-public",
    "junior_exec-public",
    "referee-public",
    "referee-private",
    "assigned_referee-public",
    "assigned_referee-private",
    *_BELOW_COMMITTEE_STAFF,
)
# The public (no role or link here) gets a 404 on every page but core.mixins.PUBLIC_PAGES, so
# the closed pages below need an exemption only for linked people who get the public view.
_LINKED_PUBLIC_VIEW = (
    "referee-public",
    "referee-private",
    "assigned_referee-public",
    "assigned_referee-private",
    *_BELOW_COMMITTEE_STAFF,
)
# The public Displays card: a pick list and Show (a GET form to tournament:show_display), which the
# crawl does not follow. Next matches is one of what a visitor may pick there (Shape 28, must-have 6).
_DISPLAYS_CARD = (
    # The public world's visitors and below-committee callers; a scorer is on the staff dashboard.
    tuple(c for c in _PUBLIC_LEAGUE_CALLERS if c.endswith("-public") and c != "scorer-public"),
    "the Displays card's links to Next matches became a pick list and Show, a GET form the crawl "
    "does not follow (Shape 28, must-have 6); organizers reach them on the Displays page",
)
_TEAMS_FIELDS_REMOVED = (
    _LINKED_PUBLIC_VIEW,
    "Teams and Fields buttons removed from the public league/dashboard view "
    "(user decision 2026-11-19)",
)
_TASKS_LINE_REMOVED = (
    _BELOW_COMMITTEE_STAFF,
    "Leagues · Teams · Referees line removed from the public league/dashboard view "
    "(user decision 2026-11-19)",
)
_STAGE_PAGES_UNLINKED = (
    _LINKED_PUBLIC_VIEW,
    "without a stage page of their own (schedule.view: Progress) the sport overview's stage "
    "pills link the league's full standings (user decision 2026-11-19)",
)

# route name -> (the test ids it is exempt for, the decision). Unlike ``UNLINKED`` this hides the
# route for the named callers only, so a staff gap on the same route still fails.
UNLINKED_FOR_CALLERS: dict[str, tuple[tuple[str, ...], str]] = {
    "soccer:next_matches": _DISPLAYS_CARD,
    "soccer:league_next_matches": _DISPLAYS_CARD,
    "tournament:team_list": _TEAMS_FIELDS_REMOVED,
    "tournament:team_schedule": (
        _PUBLIC_LEAGUE_CALLERS,
        "Teams and Fields buttons removed from the public league/dashboard view "
        "(user decision 2026-11-19)",
    ),
    "tournament:locations": _TEAMS_FIELDS_REMOVED,
    "tournament:team_list_all": _TASKS_LINE_REMOVED,
    "tournament:referee_detail": _TASKS_LINE_REMOVED,
    "tournament:referee_matches": _TASKS_LINE_REMOVED,
    "rescue:stage": _STAGE_PAGES_UNLINKED,
    "rescue:stage_ranking": _STAGE_PAGES_UNLINKED,
    "soccer:stage_standings": _STAGE_PAGES_UNLINKED,
    "tournament:referee_list": (
        _LINKED_PUBLIC_VIEW,
        "Referees card removed from the public sport overview (user decision 2026-11-19)",
    ),
    "documents:hub": (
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
    "inspection:checklists": (
        ("onstage.committee-private", "onstage.committee-public"),
        "the world has no OnStage league, and the sidebar groups (the only link) exist per sport with a league",
    ),
    "inspection:checklist_edit": (
        ("onstage.committee-private", "onstage.committee-public"),
        "the world has no OnStage league, and the sidebar groups (the only link) exist per sport with a league",
    ),
    "inspection:setup": (
        ("onstage.committee-private", "onstage.committee-public"),
        "the world has no OnStage league, and the sidebar groups (the only link) exist per sport with a league",
    ),
    "tournament:team_event_create": (
        ("onstage.committee-private", "onstage.committee-public"),
        "the world has no OnStage league, and the sidebar groups (the only link) exist per sport with a league",
    ),
    # The OnStage overview and its People tool: linked from the sidebar's OnStage group and the
    # topbar trail of an OnStage league's pages; the world has no OnStage league.
    **{
        name: (
            tuple(f"{kind}-{world}" for kind in CALLERS for world in ("public", "private")),
            "the world has no OnStage league, and the OnStage group and trail (the only links) "
            "exist only with one",
        )
        for name in ("onstage:landing", "onstage:people")
    },
}


# The callers of the reachability world that hold a role and have no volunteer application.
_WITHOUT_APPLICATION = (
    "host-private",
    "host-public",
    "region_admin-private",
    "region_admin-public",
    "reviewer_row-private",
    "reviewer_row-public",
    "superuser-private",
    "superuser-public",
)

# route name -> (the test ids "<caller>-<public|private>" it is missing for, ledger row, the
# wave-3 task that links it ("" when none is named yet), why it is unreached today).
# Written from the first full run (2026-11-07). The 34 entries that named the sweep row DW7-L58
# were triaged by W3-GAPS: some became world state (``reach_world``), some moved to ``UNLINKED``,
# and the real gaps got a ledger row of their own, ``GAP-<url name>``
# (2026-11-07/checks/gaps-rows.tsv). Those rows wait for the user's answer on where the link goes.
KNOWN_GAPS: dict[str, tuple[tuple[str, ...], str, str, str]] = {
    "soccer:league_next_matches": (
        (
            "assigned_referee-private",
            "foreign_admin-private",
            "referee-private",
            "rescue.judge-private",
            "rescue.reviewer-private",
            "reviewer_row-private",
            "rescue.inspector-private",
            "soccer.inspector-private",
            "rescue.interviewer-private",
            "soccer.interviewer-private",
            "soccer.reviewer-private",
            "viewer-private",
            "onstage.judge-private",
            "onstage.reviewer-private",
        ),
        "NV-01 (open)",
        "",
        "per-league display screen; linked from a ready-made display on the Displays page, which a private"
        " tournament shows only to the organizers (DBONLY #7)",
    ),
    "soccer:next_matches": (
        (
            "assigned_referee-private",
            "foreign_admin-private",
            "referee-private",
            "rescue.judge-private",
            "rescue.reviewer-private",
            "reviewer_row-private",
            "rescue.inspector-private",
            "soccer.inspector-private",
            "rescue.interviewer-private",
            "soccer.interviewer-private",
            "soccer.reviewer-private",
            "viewer-private",
            "onstage.judge-private",
            "onstage.reviewer-private",
        ),
        "NV-01 (open)",
        "",
        "display screen for the venue; linked from a ready-made display on the Displays page, which a private"
        " tournament shows only to the organizers (DBONLY #7)",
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
            "assigned_referee-private",
            "assigned_referee-public",
            "host-private",
            "host-public",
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
            "rescue.inspector-private",
            "rescue.inspector-public",
            "soccer.inspector-private",
            "soccer.inspector-public",
            "rescue.interviewer-private",
            "rescue.interviewer-public",
            "soccer.interviewer-private",
            "soccer.interviewer-public",
            "soccer.reviewer-private",
            "soccer.reviewer-public",
            "superuser-private",
            "superuser-public",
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
            "superuser-private",
            "superuser-public",
        ),
        "GAP-entry_withdraw",
        "",
        "Rescue stage team list: reached from the list page, which no Rescue page links",
    ),
    "tournament:person_edit": (
        (
            "onstage.committee-private",
            "onstage.committee-public",
            "rescue.committee-private",
            "rescue.committee-public",
        ),
        "GAP-person_edit",
        "",
        "the world's one person has no sport, so no sport's People list names them; a committee opens a person from its sport's People list (core/tests/test_person_page.py)",
    ),
    "tournament:referee_detail": (
        (
            "referee-private",
            "referee-public",
            "assigned_referee-private",
            "assigned_referee-public",
        ),
        "GAP-referee_detail",
        "W3-E9",
        "a referee may open another referee's page; the Referees entry is staff only now (VA-01) and the names are not links for them (the public gets a 404, user decision 2026-11-19)",
    ),
    "tournament:referee_matches": (
        (
            "referee-private",
            "referee-public",
            "assigned_referee-private",
            "assigned_referee-public",
        ),
        "GAP-referee_detail",
        "W3-E9",
        "a referee may open another referee's schedule; it is linked from the referee's page, which they cannot reach",
    ),
    "tournament:setup_modules": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "scorer-private",
            "scorer-public",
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
            "referee-private",
            "referee-public",
            "assigned_referee-private",
            "assigned_referee-public",
        ),
        "GAP-team_list_all",
        "W3-E7",
        "referees may open the Teams page; the Teams entry is staff only now (VA-01) (the public gets a 404, user decision 2026-11-19)",
    ),
    **{
        name: (
            _WITHOUT_APPLICATION,
            f"GAP-{name.split(':')[1]}",
            "",
            "applicant-only page (owner decision 2026-12-15, #691): linked from 'Your checklist'"
            " in the sidebar, which shows only to someone with an application; these callers"
            " hold a role and never applied",
        )
        for name in (
            "tournament:volunteer_checklist",
            "tournament:volunteer_accommodation",
        )
    },
}


# ---------------------------------------------------------------------------
# The world: ``build_world`` plus the states that only show some links
# ---------------------------------------------------------------------------


def reach_world(public: bool):
    """``build_world`` plus the states in which a linked page appears (W3-GAPS).

    The shared world (also used by the access matrix) is left alone; these are only added here:

    * (the stages sit in this order: Bracket, Group, the stage Group feeds, Swiss)
    * a Swiss stage with round 1 generated (so its team list is locked) and reported, rounds
      left: the fixtures page offers "Next round" and "Delete all matches of this stage", and
      the to-do list offers "Generate round 2" (``stage_next_round``,
      ``stage_next_round_confirm``, ``stage_unfreeze``);
    * a finished round-robin stage that a later stage takes teams from: the League page's
      "Advance to ..." button (``advance_preview``);
    * an empty single-elimination stage: "Plan the bracket ahead" (``stage_plan_fixtures_confirm``);
    * a message sent today: the "View" button of the outgoing list (``mail_detail``);
    * a soccer document edited after it was made from its template (``documents:reset``);
    * a rubric on each handed-in document, so My reviews lists the teams (``documents:review_team``);
    * accommodation on: the volunteer links show "Accommodation" (``volunteer_accommodation``).
    """
    from django.utils import timezone

    from core.models import BadgeKind
    from core.tests.factories import OutboundEmailFactory
    from rescue.maps.tile_library.stage_tiles import stage_label

    world = build_world(public)
    # Badge setup offers Delete only for a custom kind that no badge uses.
    BadgeKind.objects.create(tournament=world.tournament, key="guest", name="Guest")
    # The Tile set tab starts filtered to the label the stage loaded.
    if label := stage_label(world.stage_tile.stage):
        world.stage_tile.labels = [label]
        world.stage_tile.save(update_fields=["labels"])
    world.tournament.accommodation_enabled = True
    world.tournament.save(update_fields=["accommodation_enabled"])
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
            ReviewQuestionFactory(review_block=ReviewBlockFactory(document=document))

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

    # Sent two days ago, so it is listed only behind "Show messages from before today" and the
    # crawl reaches it the same way whatever the time of day (it used to fail past midnight).
    OutboundEmailFactory(
        tournament=world.tournament,
        team=world.team[SOCCER],
        status="sent",
        sent_at=timezone.now() - datetime.timedelta(days=2),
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


def _calendar_list(client, html) -> str:
    """The rows behind the List button of a calendar on the page. The page holds none of them: its
    script asks the data address in ``cal-data`` for them with ``?view=list`` (calendar_core.js)."""
    if 'data-view-btn="list"' not in html:
        return ""
    address = json.loads(_CALENDAR.search(html)[1])["urls"]["data"]
    response = send(client, "get", f"{address}{'&' if '?' in address else '?'}view=list")
    return response.json()["list_html"]


def _crawl(client, world, sports_by_abbrev):
    """Breadth-first from the dashboard: the set of ``(route name, sport)`` linked, and fetched."""
    prefix = f"/t/{world.tournament.slug}/"
    start = prefix
    queue = deque([(start, 0)])
    # Every fetch is a link followed on a page of the site, so ``/`` is Home, not the landing.
    client.defaults["HTTP_REFERER"] = "http://testserver/"
    seen = {start}
    linked: set = set()
    requests = 0
    while queue and requests < _MAX_REQUESTS:
        path, depth = queue.popleft()
        requests += 1
        response = send(client, "get", path)  # closes file streams, rolls back
        if depth == 0 and (key := _key(path, sports_by_abbrev)):
            linked.add(key)  # the dashboard is where everyone starts
        # The third click opens a map editor or Check course. Follow the builder tabs
        # and their actions within that map, without extending the dashboard crawl.
        map_page = _MAP_PAGE.fullmatch(path) if depth >= _DEPTH else None
        if response.status_code != 200 or (depth >= _DEPTH and not map_page):
            continue
        if not response.get("Content-Type", "").startswith("text/html"):
            continue
        html = response.content.decode()
        for href in _LINK.findall(html + _calendar_list(client, html)):
            # Outgoing messages lists only today's sent mail until "Show messages from
            # before today" (a query-only ``?earlier=1`` link on the same page) is clicked.
            # Following it keeps the seeded mail reachable when the crawl runs past midnight.
            if href.startswith("?") and "earlier=1" in href:
                href = urlsplit(path).path + href
            parts = urlsplit(href)
            target = parts.path
            if map_page and not target.startswith(map_page[1]):
                continue
            # The sport tools of the sidebar open a page through ``?sport=``: that is a
            # different screen (the Cabinet's "All <sport> teams" card), so it is followed.
            # So is Everyone's On site layout (``?view=onsite``), which links its own pages.
            keep_query = any(q in parts.query for q in ("sport=", "earlier=1", "view=onsite"))
            fetch = f"{target}?{parts.query}" if keep_query else target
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
            if map_page and (depth > _DEPTH or not _MAP_PAGE.fullmatch(target)):
                continue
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
