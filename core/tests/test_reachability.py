"""Every screen a role may open is reachable from the navigation for that role (W3-R2, DW7-L58 d).

Extends ``test_role_link_crawl.py`` (which proves no link leads to a refusal) with the opposite
direction: a screen that the access matrix lets a caller open must be reachable by clicking from
the tournament dashboard (depth 3). A screen that is only reachable by typing its URL is a
"DB-only" feature of the navigation (DBONLY.md section d) and fails here, naming the route and
the caller.

Inputs, all reused from ``test_access_matrix.py``: ``CALLERS``, ``build_world``, the route
walk and ``expected_outcome``. Only tournament-mounted GET routes are compared; root-mounted
routes (login, join, shortlinks, ...) are outside the dashboard crawl by definition.

Two explicit lists, both keyed by route name, are the only ways a route escapes:

* ``UNLINKED``: the route is not a screen that a menu should offer (token pages, APIs, exports,
  data feeds, legacy redirects, pages opened only by a mail or a QR code, ...), each with its
  reason. Growing it needs the user's OK (plan section 0 and W3-R2).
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

pytestmark = pytest.mark.django_db

SOCCER, RESCUE = Sport.SOCCER.value, Sport.RESCUE.value

_LINK = re.compile(r"""(?:href|data-href)=["']([^"'#]+)""")
# Never requested while crawling (they act or download), but still counted as "linked".
_NO_FETCH = re.compile(r"logout|/export|\.csv|/download|/print|/ics")
_DEPTH = 3
_MAX_REQUESTS = 2500


# ---------------------------------------------------------------------------
# The exemptions
# ---------------------------------------------------------------------------

# route name -> why it is not a screen to link to. Growing this needs the user's OK.
UNLINKED: dict[str, str] = {
    "materials:team_material": (
        "token page: opened from the team's own portal link, never from the staff navigation"
    ),
    "materials:team_portal_home": ("token page: the team's portal, opened from the mailed link"),
    "rescue:team_cabinet": ("token page: the team's cabinet, opened from the portal link"),
    "rescue:team_cabinet_file": ("token page and download: a cabinet file served to a team portal"),
    "rescue:team_document": ("token page: the team's document form, opened from the portal link"),
    "rescue:team_portal_home": ("token page: the team's portal, opened from the mailed link"),
    "rescue:team_reservation": ("token page: the team's booking page, opened from the portal link"),
    "rescue:team_survey": ("token page: the team's survey form, opened from the portal link"),
    "rescue:document_answer_image": (
        "token download: an image inside a team's answer, loaded by the page that shows it"
    ),
    "materials:review_file": ("download: an uploaded file served to the reviewer page"),
    "rescue:document_review_file": ("download: an uploaded file served to the reviewer page"),
    "rescue:survey_answer_file": ("download: an uploaded survey file served to the answers page"),
    "rescue:stage_map_export": ("export: downloads the map list"),
    "rescue:stage_ranking_print": (
        "print view: a plain print layout, opened by the browser's print button"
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
}


# route name -> (the test ids "<caller>-<public|private>" it is missing for, ledger rows, the
# wave-3 task that links it ("" when none is named yet), why it is unreached today).
# Written from the first full run (2026-11-07). "DW7-L58" alone means the sweep row itself: no
# row owns the page yet. The checker decides, for each such entry, between "give the world the
# state that shows the link", "add the link" (a new ledger row) and "move it to UNLINKED".
KNOWN_GAPS: dict[str, tuple[tuple[str, ...], str, str, str]] = {
    "materials:cabinet_browse": (
        ("rescue.committee-private", "rescue.committee-public"),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "materials:import_teams": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "TM-04",
        "W3-E2",
        "import teams: no button leads there",
    ),
    "materials:item_files": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "materials:item_files_wide": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "materials:reset_item": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "materials:review_team": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "DO-15 (open)",
        "",
        "Soccer review route with no link; the Rescue-named twin is linked (DBONLY (d))",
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
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "soccer:advance_placement": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "soccer:advance_preview": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "soccer:advance_report": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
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
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "soccer:inspection_surplus_robots": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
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
        ),
        "NV-01 (open)",
        "",
        "per-league display screen; linked from nowhere (DBONLY #7)",
    ),
    "soccer:match_edit": (
        ("assigned_referee-private", "assigned_referee-public"),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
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
        ),
        "NV-01 (open)",
        "",
        "display screen for the venue; linked from nowhere (DBONLY #7)",
    ),
    "soccer:stage_rest_clashes": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "tournament:calendar_referees": (
        (
            "rescue.committee-private",
            "rescue.committee-public",
            "scorer-private",
            "scorer-public",
            "soccer.scorekeeper-private",
            "soccer.scorekeeper-public",
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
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
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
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
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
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
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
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
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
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
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "tournament:league_list": (
        ("anon-public", "inactive_host-public", "inactive_superuser-public"),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "tournament:mail_detail": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "tournament:referee_conflict_create": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "tournament:referee_detail": (
        ("anon-public", "inactive_host-public", "inactive_superuser-public"),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "tournament:referee_matches": (
        ("anon-public", "inactive_host-public", "inactive_superuser-public"),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "tournament:setup_inspection": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "superuser-private",
            "superuser-public",
        ),
        "IN-07",
        "W3-C1",
        "wizard-only Inspection page; the wizard step is redesigned and the stray pages go",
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
    "tournament:stage_continue_checks": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "rescue.committee-private",
            "rescue.committee-public",
            "scorer-private",
            "scorer-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "soccer.scorekeeper-private",
            "soccer.scorekeeper-public",
            "superuser-private",
            "superuser-public",
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "tournament:stage_create_next": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "tournament:stage_next_round": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "tournament:stage_next_round_confirm": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "tournament:stage_plan_fixtures_confirm": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "soccer.committee-private",
            "soccer.committee-public",
            "superuser-private",
            "superuser-public",
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "tournament:stage_series": (
        (
            "host-private",
            "host-public",
            "region_admin-private",
            "region_admin-public",
            "superuser-private",
            "superuser-public",
        ),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "tournament:stage_unfreeze": (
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
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "tournament:team_event_cancel": (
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
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "tournament:team_event_delete": (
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
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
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
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
    "tournament:team_list_all": (
        ("anon-public", "inactive_host-public", "inactive_superuser-public"),
        "DW7-L58",
        "",
        "not reached from the dashboard in the test world: check whether it is a state-dependent link (then the world needs that state) or a real gap",
    ),
}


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
            target = urlsplit(href).path
            if not target.startswith(prefix):
                continue
            if key := _key(target, sports_by_abbrev):
                linked.add(key)
            if target in seen or _NO_FETCH.search(target):
                continue
            seen.add(target)
            queue.append((target, depth + 1))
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
    world = build_world(public)
    caller = CALLERS[kind]
    sports_by_abbrev = {league.abbrev: sport for sport, league in world.league.items()}

    wanted = _expected_screens(world, caller, kind, public, sports_by_abbrev)
    linked = _crawl(new_client(kind, world), world, sports_by_abbrev)

    test_id = f"{kind}-{'public' if public else 'private'}"

    def known(name):
        return name in KNOWN_GAPS and test_id in KNOWN_GAPS[name][0]

    missing = {key: label for key, label in wanted.items() if key not in linked}
    missing = {k: v for k, v in missing.items() if k[0] not in UNLINKED}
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
