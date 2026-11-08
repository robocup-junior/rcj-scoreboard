"""The archive lock over every route the resolver knows (#45, #213).

The routes, the world they point at and the callers are the access matrix's
(``core/tests/test_access_matrix.py``), so both suites walk the same list. This module
adds what archiving does to each route, and ``test_every_route_has_an_archive_rule``
fails, naming the route, until a new one is listed here:

* ``READ_ONLY``: tournament pages with no unsafe handler; archiving changes nothing;
* ``LOCKED``: every unsafe method the view handles answers 423 when archived;
* ``ALLOWED``: views that set ``allow_when_archived``, with the reason;
* ``ROOT``: root-mounted routes, each with what it does to an archived tournament;
  the Django admin (``admin/``) and DEBUG media (``^media/``) by prefix.

For each route x league x handled method, ``test_route_on_an_archived_tournament`` asks
every caller, on a private and on a public tournament: a write answers 423 exactly where
the live tournament would have let the caller in (outsiders keep their 404 / 403 / login
page), reads keep their live answer, and nothing in the database, MEDIA_ROOT or the mail
outbox changes. Then the same write on the unarchived tournament is not locked.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from io import BytesIO

import pytest
from django.apps import apps
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.signals import request_finished
from django.db import close_old_connections
from PIL import Image

from core.mixins import PublicOrMemberMixin, RoleRequiredMixin
from core.models import Tournament
from core.tests.factories import TeamFactory
from core.tests.test_access_matrix import (
    CALLERS,
    GLOBAL_ROUTES,
    TOKEN,
    TOURNAMENT_ROUTES,
    Outcome,
    _gate_outcome,
    build_world,
    crash_note,
    expected_outcome,
    new_client,
    observed_outcome,
    route_kwargs,
    send,
    url_for,
)
from rescue.portal import TeamPortalMixin
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db

UNSAFE = ("post", "put", "patch", "delete")

# ---------------------------------------------------------------------------
# The inventory
# ---------------------------------------------------------------------------

READ_ONLY = frozenset(
    {
        "materials:import_teams",
        "materials:results",
        "soccer:match_entry_row",
        "soccer:referee_plan_preview",
        "tournament:dashboard",
        "tournament:calendar",
        "tournament:setup",
        "tournament:setup_people",
        "tournament:setup_review",
        "tournament:setup_days",
        "tournament:setup_leagues",
        "tournament:setup_plans",
        "tournament:setup_venue",
        "tournament:calendar_data",
        "tournament:audience_preview",
        "tournament:calendar_referees",
        "tournament:calendar_marks",
        "tournament:calendar_publish_preview",
        "tournament:league_list",
        "tournament:league_detail",
        "tournament:entry_list",
        "tournament:stage_autoplace_report",
        "tournament:team_list",
        "tournament:team_list_all",
        "tournament:field_list",
        "tournament:field_list_all",
        "tournament:referee_list",
        "tournament:referee_matches",
        "tournament:my_matches",
        "tournament:mail_sent_log",
        "tournament:mail_outgoing",
        "tournament:mail_drafts",
        "tournament:mail_detail",
        "tournament:notification_log",
        "tournament:notification_lookup",
        "tournament:mail_template_list",
        "soccer:next_matches",
        "soccer:league_next_matches",
        "soccer:league_standings",
        "soccer:award_ranking",
        "soccer:stage_standings",
        "soccer:results_entry",
        "soccer:stage_progress",
        "tournament:stage_continue_checks",
        "soccer:advance_preview",
        "soccer:advance_report",
        "soccer:advance_pairings",
        "soccer:advance_placement",
        "soccer:inspection_checklists",
        "soccer:inspection_dashboard",
        "soccer:inspection_scan_robot",
        "soccer:inspection_profile",
        "soccer:inspection_items",
        "soccer:robot_photo_image",
        "rescue:landing",
        "rescue:league",
        "rescue:stage",
        "rescue:stage_ranking_print",
        "rescue:stage_map_export",
        "rescue:stage_maps_pdf",
        "rescue:document_admin",
        "rescue:my_reviews",
        "rescue:document_review_queue",
        "rescue:document_review_file",
        "materials:review_queue",
        "materials:review_file",
        "materials:my_reviews",
        "rescue:document_answer_image",
        "rescue:cabinet_browse",
        "materials:cabinet_browse",
        "materials:submissions",
        "rescue:cabinet_file",
        "rescue:survey_answer_file",
        "rescue:reservation_bookings",
        "rescue:team_portal_home",
        "materials:team_portal_home",
        "rescue:team_cabinet",
        "rescue:team_cabinet_file",
        "tournament:team_schedule",
        "tournament:team_import_template",
        "tournament:team_import_example",
        "tournament:referee_import_template",
        "tournament:volunteer_list",
        "tournament:volunteer_setup",
        "tournament:volunteer_import_template",
        "tournament:activity",
        "tournament:activity_csv",
        "tournament:ical_links",
        "tournament:team_event_list",
        "soccer:landing",
        "soccer:volunteers",
        "rescue:volunteers",
    }
)

LOCKED = frozenset(
    {
        "soccer:inspection_checklist_new",
        "soccer:inspection_checklist_edit",
        "soccer:inspection_checklist_copy",
        "soccer:inspection_checklist_delete",
        "tournament:field_detail",
        "tournament:field_detail_all",
        "tournament:edit",
        "tournament:schedule_settings",
        "tournament:referee_plan_settings",
        "tournament:notification_settings",
        "tournament:notification_welcome",
        "tournament:mail_outgoing_action",
        "tournament:mail_draft_delete",
        "tournament:my_notifications",
        "tournament:team_follow",
        "tournament:delete",
        "tournament:catigoal_refresh",
        "tournament:setup_checklist_toggle",
        "tournament:visibility",
        "tournament:setup_move",
        "tournament:stage_series",
        "tournament:join_settings",
        "tournament:join_warning_done",
        "tournament:volunteer_peer_roles",
        "tournament:setup_breaks_add",
        "tournament:setup_inspection",
        "tournament:notification_reminders",
        "tournament:join_link_action",
        "tournament:join_link_create",
        "tournament:setup_reminders",
        "tournament:volunteer_request_decide",
        "tournament:league_create",
        "tournament:league_select",
        "tournament:league_reorder",
        "tournament:todo_dismiss",
        "tournament:todo_restore",
        "tournament:league_edit",
        "tournament:league_delete",
        "tournament:stage_create",
        "tournament:stage_apply_suggestion",
        "tournament:stage_reorder",
        "tournament:stage_edit",
        "tournament:stage_delete",
        "tournament:stage_create_next",
        "tournament:entry_create",
        "tournament:entry_populate_from_source",
        "tournament:entry_bulk_update",
        "tournament:entry_delete",
        "tournament:entry_withdraw",
        "tournament:entry_activate",
        "tournament:stage_unfreeze",
        "tournament:stage_generate_fixtures_confirm",
        "tournament:stage_plan_fixtures_confirm",
        "tournament:stage_next_round",
        "tournament:stage_next_round_confirm",
        "tournament:stage_autoplace_confirm",
        "tournament:team_create",
        "tournament:team_edit",
        "tournament:team_reminders",
        "tournament:team_delete",
        "tournament:team_import",
        "tournament:team_import_confirm",
        "tournament:field_create",
        "tournament:field_edit",
        "tournament:field_delete",
        "tournament:field_create_all",
        "tournament:field_types",
        "tournament:field_type_delete",
        "tournament:field_names_all",
        "tournament:field_edit_all",
        "tournament:field_delete_all",
        "tournament:referee_create",
        "tournament:referee_past_events",
        "tournament:referee_detail",
        "tournament:referee_edit",
        "tournament:referee_delete",
        "tournament:calendar_referees_paint",
        "tournament:referee_conflict_create",
        "tournament:referee_conflict_reason",
        "tournament:referee_conflict_delete",
        "tournament:staff_roles",
        "tournament:mail_compose",
        "tournament:mail_template_create",
        "tournament:mail_template_save_as",
        "tournament:mail_template_save_text",
        "tournament:mail_recipients",
        "tournament:mail_template_edit",
        "tournament:mail_template_delete",
        "soccer:match_edit",
        "soccer:match_referee_app",
        "soccer:match_referee_app_revoke",
        "soccer:match_inspection_confirm",
        "soccer:match_referee_assign",
        "soccer:match_referee_remove",
        "soccer:match_referee_pin",
        "soccer:referee_plan",
        "soccer:referee_plan_apply",
        "soccer:match_result_json",
        "soccer:match_reopen",
        "soccer:match_reopen_confirm",
        "soccer:advance_confirm",
        "soccer:advance_teams",
        "soccer:advance_seeding",
        "soccer:advance_generate",
        "soccer:robot_inspection",
        "soccer:robot_inspection_clear",
        "soccer:robot_inspection_delete",
        "soccer:robot_rename",
        "soccer:inspection_surplus_robots",
        "soccer:robot_module_register",
        "soccer:robot_module_attach",
        "soccer:robot_module_detach",
        "soccer:robot_photo_upload",
        "soccer:robot_photo_delete",
        "soccer:inspection_modules",
        "tournament:setup_modules",
        "soccer:inspection_module_edit",
        "soccer:inspection_module_delete",
        "rescue:rounds",
        "rescue:round_delete",
        "rescue:fields",
        "rescue:field_delete",
        "rescue:stage_create",
        "rescue:stage_maps",
        "rescue:stage_map_editor",
        "rescue:stage_map_delete",
        "rescue:stage_map_import",
        "rescue:stage_map_save_as",
        "rescue:stage_schedule",
        "rescue:stage_runs",
        "rescue:stage_run_edit",
        "rescue:stage_run_judge_line",
        "rescue:stage_run_judge_maze",
        "rescue:stage_run_judge_simulation",
        "rescue:stage_technical_challenge",
        "rescue:stage_ranking",
        "materials:hub",
        "materials:mail_texts",
        "materials:reviewers",
        "materials:config",
        "materials:config_wide",
        "soccer:award_ranking_settings",
        "soccer:award_ranking_publish",
        "soccer:award_ranking_override",
        "soccer:award_ranking_gameplay_override",
        "soccer:final_ranking_publish",
        "soccer:place_override",
        "soccer:qualify_override",
        "soccer:award_scores",
        "materials:delete",
        "materials:delete_wide",
        "materials:use_standard",
        "materials:reset_item",
        "materials:item_files",
        "materials:item_files_wide",
        "materials:review_config",
        "materials:review_assignments",
        "materials:review_status",
        "materials:review_team",
        "materials:team_material",
        "materials:team_material_upload_image",
        "materials:team_portal_calendar",
        "rescue:document_config",
        "rescue:document_config_teams",
        "rescue:document_review_config",
        "rescue:document_review_assignments",
        "rescue:document_review_status",
        "rescue:document_review_team",
        "rescue:cabinet_league",
        "rescue:cabinet_team",
        "rescue:cabinet_everyone",
        "rescue:cabinet_sport",
        "rescue:survey_list",
        "rescue:survey_edit",
        "rescue:survey_answers",
        "rescue:reservation_list",
        "rescue:reservation_edit",
        "rescue:reservation_slots",
        "rescue:reservation_slot_delete",
        "rescue:team_document",
        "rescue:team_document_upload_image",
        "rescue:team_survey",
        "rescue:team_reservation",
        "rescue:team_portal_regenerate",
        "tournament:referee_import",
        "tournament:referee_import_confirm",
        "tournament:volunteer_create",
        "tournament:volunteer_edit",
        "tournament:volunteer_delete",
        "tournament:volunteer_import",
        "tournament:volunteer_import_confirm",
        "tournament:volunteer_inline_assign",
        "tournament:volunteer_role_create",
        "tournament:volunteer_role_edit",
        "tournament:volunteer_role_delete",
        "tournament:volunteer_event_create",
        "tournament:volunteer_event_edit",
        "tournament:volunteer_event_delete",
        "tournament:calendar_paint",
        "tournament:calendar_move",
        "tournament:calendar_swap",
        "tournament:calendar_shift",
        "tournament:calendar_unplace",
        "tournament:calendar_publish",
        "tournament:calendar_event_move",
        "tournament:calendar_reminders",
        "tournament:ical_link_create",
        "tournament:ical_link_rotate",
        "tournament:ical_link_revoke",
        "tournament:my_matches_calendar",
        "tournament:team_event_create",
        "tournament:event_categories",
        "tournament:event_category_delete",
        "tournament:contact_kinds",
        "tournament:contact_kind_delete",
        "tournament:team_event_edit",
        "tournament:team_event_cancel",
        "tournament:team_event_reinstate",
        "tournament:team_event_discard",
        "tournament:team_event_delete",
        "tournament:team_event_people",
        "tournament:team_event_publish",
        "soccer:match_schedule",
        "soccer:stage_schedule",
        "soccer:stage_rest_clashes",
        "soccer:stage_ripple",
        "soccer:stage_publish",
        "tournament:calendar_move_column",
    }
)

# ``allow_when_archived = True``: a POST that must keep working on an archived tournament.
ALLOWED = {
    "tournament:archive": "the archive switch itself: an organizer must be able to unarchive",
    "tournament:volunteer_request": 'answers "closed" itself on an archived tournament; a late request is refused under the lock',
    "soccer:match_code_redirect": "redirects an old match code to its number; writes nothing",
    "soccer:match_code_redirect_path": "redirects an old match code to its number; writes nothing",
    "soccer:dashboard_jump_to_match": "looks a match code up and redirects; writes nothing",
    "tournament:event_plan": "computes where calendar items would go; writes nothing",
    "tournament:event_probe": "computes the warnings of proposed calendar items; writes nothing",
}

# What each root-mounted route does to an archived tournament's data.
R_NONE = "touches no tournament data"
R_JOIN = (
    "a referee joins under the tournament row lock, which refuses an archived one (test_join_views)"
)
R_NEW = "creates a new tournament; there is no archived one to protect"
R_API = "referee API: refuses with 423 in MatchResultAPIView (tests below)"
R_IMPORT = "CatiGoal: commit_plan raises ImportConflict (tests below)"
R_TELEMETRY = (
    "mail tracking: records opens/clicks of mail already sent, also for an archived "
    "tournament (open question, pinned below)"
)
R_PRIVACY = (
    "token link: opting out only removes consent and stays allowed when archived; switching "
    "on is refused in the view (tests in test_notifications_optin.py)"
)
R_DJANGO_ADMIN = "Django admin: deliberately not locked (open product decision in #213)"
R_DEBUG_MEDIA = "DEBUG-only file serving; reads only"

ROOT = {
    "healthz": R_NONE,
    "core:home": R_NONE,
    "accounts:login": R_NONE,
    "accounts:login_sent": R_NONE,
    "accounts:verify": R_NONE,
    "accounts:logout": R_NONE,
    "core:shortlink_list": R_NONE,
    "core:shortlink_create": R_NONE,  # site-wide short links, not tournament rows
    "core:shortlink_edit": R_NONE,
    "core:shortlink_delete": R_NONE,
    "core:shortlink_redirect": R_NONE,
    "core:ical_feed": R_NONE,  # read-only; an archived tournament still serves its feed
    "referee_app_link": R_NONE,
    "android_assetlinks": R_NONE,
    "apple_app_site_association": R_NONE,
    "core:tournament_create": R_NEW,
    "core:catigoal_import": R_NONE,  # the preview parses and stashes the plan in the session
    "core:catigoal_import_confirm": R_IMPORT,
    "soccer_api:match_detail": R_NONE,
    "soccer_api:match_result": R_API,
    "soccer_api:match_conditions": R_API,
    "core:mail_open": R_TELEMETRY,
    "core:mail_click": R_TELEMETRY,
    "core:notify_manage": R_PRIVACY,
    "core:notify_confirm": R_PRIVACY,
    "core:notify_follow": R_PRIVACY,
    "core:my_teams": R_NONE,  # lists the caller's teams; writes nothing
    "core:my_team_calendar": (
        "locks the team's tournament row and answers 423 when archived "
        "(core/tests/test_ical_team_referee.py)"
    ),
    "core:join": R_NONE,  # the code entry form; writes nothing
    "core:join_code": R_JOIN,
    "core:organizer_request_create": R_NONE,  # a request, not a tournament row
    "core:organizer_request_list": R_NONE,
    "core:organizer_request_review": R_NEW,  # approving creates a new tournament
    "core:sport_order": R_NONE,  # the user's own sidebar order, not tournament rows
}


def _root_rule(route) -> str | None:
    if route.pattern.startswith("admin/"):
        return R_DJANGO_ADMIN
    if route.pattern.startswith("^media/"):
        return R_DEBUG_MEDIA
    return ROOT.get(route.name)


def unsafe_methods(view) -> tuple[str, ...]:
    """The unsafe methods ``view`` has a handler for (what ``archive_lock`` locks)."""
    return tuple(m for m in UNSAFE if m in view.http_method_names and hasattr(view, m))


def handled_methods(view) -> tuple[str, ...]:
    return (("get",) if hasattr(view, "get") else ()) + unsafe_methods(view)


# ---------------------------------------------------------------------------
# Completeness
# ---------------------------------------------------------------------------


def test_every_route_has_an_archive_rule():
    """A route nobody has classified for the archive lock fails here, by name."""
    problems = []
    tables = {"READ_ONLY": READ_ONLY, "LOCKED": LOCKED, "ALLOWED": set(ALLOWED)}
    for route in TOURNAMENT_ROUTES:
        homes = [label for label, names in tables.items() if route.name in names]
        if not homes:
            problems.append(
                f"{route.label}: not classified for the archive lock; add it to READ_ONLY, "
                "LOCKED or ALLOWED in core/tests/test_archive_lock.py"
            )
            continue
        if len(homes) > 1:
            problems.append(f"{route.label}: listed in {' and '.join(homes)}")
        view = route.view
        if view is None:
            problems.append(f"{route.label}: a function view; the archive lock cannot see it")
            continue
        unsafe = unsafe_methods(view)
        opted_out = getattr(view, "allow_when_archived", False)
        if homes == ["READ_ONLY"] and unsafe:
            problems.append(f"{route.label}: READ_ONLY but handles {', '.join(unsafe)}")
        if homes != ["READ_ONLY"] and not unsafe:
            problems.append(f"{route.label}: {homes[0]} but handles no unsafe method")
        if opted_out and homes != ["ALLOWED"]:
            problems.append(f"{route.label}: sets allow_when_archived but is not in ALLOWED")
        if homes == ["ALLOWED"] and not opted_out:
            problems.append(f"{route.label}: in ALLOWED but does not set allow_when_archived")
        if unsafe and not issubclass(
            view, (RoleRequiredMixin, PublicOrMemberMixin, TeamPortalMixin)
        ):
            problems.append(f"{route.label}: handles {', '.join(unsafe)} outside every lock point")
    for route in GLOBAL_ROUTES:
        if _root_rule(route) is None:
            problems.append(f"{route.label}: root-mounted route missing from ROOT")
    names = {r.name for r in TOURNAMENT_ROUTES}
    for label, table in tables.items():
        problems += [f"{label} names no route: {n}" for n in sorted(set(table) - names)]
    problems += [
        f"ROOT names no route: {n}" for n in sorted(set(ROOT) - {r.name for r in GLOBAL_ROUTES})
    ]
    assert not problems, "\n" + "\n".join(problems)


def test_inventory_sees_the_whole_resolver():
    """Every app's routes are in the walk, the admin included, so none can slip past."""
    prefixes = {r.pattern.split("/", 1)[0] for r in GLOBAL_ROUTES}
    assert {"admin", "api", "accounts"} <= prefixes
    namespaces = {r.name.split(":", 1)[0] for r in TOURNAMENT_ROUTES}
    assert namespaces == {"tournament", "soccer", "rescue", "materials"}
    assert sum(r.pattern.startswith("admin/") for r in GLOBAL_ROUTES) > 20


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

LOCKED_423 = "423 Locked"

# Snapshotting these would only see the test's own logins.
_STATE_IGNORED = {"sessions.session"}


def db_state() -> dict[str, dict]:
    state = {}
    for model in apps.get_models(include_auto_created=True):
        meta = model._meta
        if meta.proxy or not meta.managed or meta.label_lower in _STATE_IGNORED:
            continue
        pk = meta.pk.attname
        state[meta.label_lower] = {row[pk]: row for row in model._base_manager.values()}
    return state


def db_changes(before: dict, after: dict) -> list[str]:
    out = []
    for label, rows in before.items():
        now = after[label]
        if rows == now:
            continue
        added = len(now.keys() - rows.keys())
        removed = len(rows.keys() - now.keys())
        changed = sorted(
            {
                field
                for pk in rows.keys() & now.keys()
                for field, value in rows[pk].items()
                if now[pk][field] != value
            }
        )
        out.append(f"{label}: +{added} -{removed} changed {changed}")
    return out


def media_state(root) -> dict[str, int]:
    return {str(p.relative_to(root)): p.stat().st_size for p in root.rglob("*") if p.is_file()}


@dataclass
class Snapshot:
    """The database, MEDIA_ROOT and the mail outbox, to prove a request wrote nothing."""

    media_root: object

    def __post_init__(self):
        self.db = db_state()
        self.media = media_state(self.media_root)
        self.outbox = len(mail.outbox)

    def changes(self) -> list[str]:
        out = db_changes(self.db, db_state())
        media = media_state(self.media_root)
        out += [f"MEDIA_ROOT: new file {name}" for name in sorted(media.keys() - self.media.keys())]
        out += [f"MEDIA_ROOT: removed {name}" for name in sorted(self.media.keys() - media.keys())]
        if len(mail.outbox) != self.outbox:
            out.append(f"mail: {len(mail.outbox) - self.outbox} message(s) sent")
        return out


def request(client, method: str, url: str, data=None, **extra):
    """One request that is NOT rolled back (unlike the matrix's ``send``): a write that slips
    past the lock must show up in the snapshot."""
    response = getattr(client, method)(url, data if data is not None else {}, **extra)
    if response.streaming:  # see ``send`` in the access matrix
        request_finished.disconnect(close_old_connections)
        try:
            response.close()
        finally:
            request_finished.connect(close_old_connections)
    return response


def observe(response):
    return LOCKED_423 if response.status_code == 423 else observed_outcome(response)


def set_archived(tournament, archived: bool):
    tournament.is_archived = archived
    tournament.save()


def set_public(tournament, public: bool):
    with unlogged_writes("test data: each route is tried on a public and a private tournament"):
        Tournament.objects.filter(pk=tournament.pk).update(is_public=public)
    tournament.is_public = public


def archived_expected(route, caller, method: str, *, public: bool, sport, world):
    """The live tournament's answer, except that a write the caller got through to is 423.

    Public pages with a write run the view's own permission check for it before the lock
    (``PublicOrMemberMixin.check_write_permission``), so a visitor without the role keeps
    the page's 403/404 and only an authorised writer gets the 423.
    """
    method = method.upper()
    if route.name == "tournament:volunteer_request" and caller.anonymous and public:
        # Closed reads the same for everyone, so a visitor is told before signing in.
        return Outcome.NOT_FOUND
    if method == "GET" or route.name in ALLOWED:
        return expected_outcome(route, caller, method, public=public, sport=sport, world=world)
    gate = _gate_outcome(route, caller, method, public=public, sport=sport, world=world)
    return LOCKED_423 if gate is Outcome.ALLOW else gate


# Who writes through the route in the sanity checks: the first caller the gate lets in.
_WRITERS = ("host", "superuser", "assigned_referee", "reviewer_row", *CALLERS)


def writer_for(route, method: str, sport, world) -> str:
    for kind in _WRITERS:
        gate = _gate_outcome(
            route, CALLERS[kind], method.upper(), public=False, sport=sport, world=world
        )
        if gate is Outcome.ALLOW:
            return kind
    raise AssertionError(f"{route.label}: no caller may {method.upper()} here")


# ---------------------------------------------------------------------------
# The sweep
# ---------------------------------------------------------------------------


# Known gaps, by test id: each must keep failing until fixed (strict), then come off.
GAPS: dict[str, str] = {}


def _cases():
    for route in TOURNAMENT_ROUTES:
        if route.view is None:
            continue  # test_every_route_has_an_archive_rule names it
        for sport in route.sports:
            for method in handled_methods(route.view):
                league = f"-{sport}" if len(route.sports) > 1 else ""
                case_id = f"{route.name}{league}-{method}"
                marks = (
                    [pytest.mark.xfail(strict=True, reason=GAPS[case_id])]
                    if case_id in GAPS
                    else []
                )
                yield pytest.param(route, sport, method, id=case_id, marks=marks)


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    """The sweep sends a lot from one address; keep the per-process rate counters out of it."""
    from django.core.cache import cache

    cache.clear()


@pytest.mark.parametrize(("route", "sport", "method"), list(_cases()))
def test_route_on_an_archived_tournament(route, sport, method, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    world = build_world(False)
    # Teams no page has visited yet: a read that lazily creates their rows shows up.
    for league in world.league.values():
        TeamFactory(league=league)
    clients = {kind: new_client(kind, world) for kind in CALLERS}
    set_archived(world.tournament, True)
    url = url_for(route, route_kwargs(route, world, sport))

    wrong = []
    for public in (False, True):
        set_public(world.tournament, public)
        snapshot = Snapshot(tmp_path)
        for kind, client in clients.items():
            want = archived_expected(
                route, CALLERS[kind], method, public=public, sport=sport, world=world
            )
            response = request(client, method, url)
            if note := crash_note(client, response):
                wrong.append(f"{kind} ({'public' if public else 'private'}): {note}")
                continue
            got = observe(response)
            if got != want:
                wrong.append(
                    f"{kind} ({'public' if public else 'private'}): expected "
                    f"{getattr(want, 'name', want)}, got {getattr(got, 'name', got)} "
                    f"({response.status_code})"
                )
            if got == LOCKED_423 and b"Changes are locked" not in response.content:
                wrong.append(f"{kind}: the 423 is not the archived page")
        wrong += [f"wrote ({'public' if public else 'private'}): {c}" for c in snapshot.changes()]
    assert not wrong, f"{method.upper()} {url} on an archived tournament:\n" + "\n".join(wrong)

    if method == "get" or route.name in ALLOWED:
        return

    set_public(world.tournament, False)
    writer = clients[writer_for(route, method, sport, world)]
    snapshot = Snapshot(tmp_path)
    response = request(writer, method, url, HTTP_ACCEPT="application/json")
    assert response.status_code == 423
    assert response.json() == {"ok": False, "reason": "archived"}
    assert snapshot.changes() == []

    set_archived(world.tournament, False)
    response = send(writer, method, url)
    assert response.status_code != 423, f"{method.upper()} {url} is locked on a live tournament"
    assert crash_note(writer, response) is None, crash_note(writer, response)


# ---------------------------------------------------------------------------
# Real writes: an empty POST proves the lock answers, a valid one that it guards
# ---------------------------------------------------------------------------


def _png(name="photo.png"):
    image = BytesIO()
    Image.new("RGB", (2, 2), "red").save(image, format="PNG")
    return SimpleUploadedFile(name, image.getvalue(), content_type="image/png")


def _mail_to_a_mentor(world):
    # Mail goes to the team's contacts (#359), not to its legacy mentor_email.
    team = world.team["soccer"]
    team.contacts.get_or_create(email="mentor@example.test", defaults={"kind": "mentor"})
    return {"teams": [team.pk], "subject": "Hello", "html_body": "<p>Hi</p>", "plain_body": ""}


def _host_is_a_contact(world):
    # The route is for a team's contacts and linked referees; make the writing host one.
    from core.models import TournamentMembership

    for membership in TournamentMembership.objects.filter(tournament=world.tournament, role="host"):
        world.team["soccer"].contacts.get_or_create(
            email=membership.user.email, defaults={"kind": "mentor"}
        )
    return {"action": "on"}


def _follow_a_team(world):
    from core.models import NotificationSettings

    NotificationSettings.objects.update_or_create(
        tournament=world.tournament,
        defaults={"enabled": True, "public_follow_enabled": True},
    )
    return {"email": "visitor@example.test"}


def _team_with_a_contact(world):
    # The team form saves its contact formset (#359) in the same request.
    return {
        "name": "Late Entry",
        "contacts-TOTAL_FORMS": "1",
        "contacts-INITIAL_FORMS": "0",
        "contacts-MIN_NUM_FORMS": "0",
        "contacts-MAX_NUM_FORMS": "100",
        "contacts-0-kind": "mentor",
        "contacts-0-name": "Late Mentor",
        "contacts-0-email": "late.mentor@example.test",
    }


def _field_for_soccer_only(world):
    # The field form (#377) also sets the field's leagues: drop RL, keep SO.
    field = world.field
    return {
        "name": field.name,
        "short_name": field.short_name,
        "scope": "listed",
        "leagues": [world.league["soccer"].pk],
    }


def _referees_needed(world):
    # "Place without referees" (#376) sets the stage's referees per match to 0.
    from soccer.models import SoccerStageConfig

    SoccerStageConfig.objects.filter(stage__league__tournament=world.tournament).update(
        referees_per_match=None
    )
    return {"action": "without_referees"}


def _seed_one_entry(world):
    """The inline group / seed form of the soccer stage, with the first team's seed changed."""
    from core.models import StageEntry

    stage = world.stage["soccer"]
    with unlogged_writes("test data: unfrozen, unseeded entries"):
        StageEntry.objects.filter(stage=stage).update(frozen_at=None, seed=None, group=None)
    entries = list(stage.entries.order_by("pk"))
    body = {
        "form-TOTAL_FORMS": str(len(entries)),
        "form-INITIAL_FORMS": str(len(entries)),
        "form-MIN_NUM_FORMS": "0",
        "form-MAX_NUM_FORMS": "1000",
    }
    for i, entry in enumerate(entries):
        body[f"form-{i}-id"] = str(entry.pk)
        body[f"form-{i}-group"] = ""
        body[f"form-{i}-seed"] = "1" if i == 0 else ""
        body[f"form-{i}-orig_group"] = ""
        body[f"form-{i}-orig_seed"] = ""
    return body


def _reset_to_source(world):
    """The world's first stage has no fixtures and misses one league team: Reset adds it."""
    from core.models import StageEntry
    from core.tests.factories import TeamFactory

    stage = world.stage["soccer"]
    with unlogged_writes("test data: an unfrozen stage without fixtures"):
        stage.matches.all().delete()
        StageEntry.objects.filter(stage=stage).update(frozen_at=None)
    TeamFactory(league=stage.league)
    return {}


def _generate_fixtures(world):
    """The world's soccer stage without fixtures: Generate commits the previewed plan."""
    from core.models import StageEntry

    stage = world.stage["soccer"]
    with unlogged_writes("test data: an unfrozen stage without fixtures"):
        stage.matches.all().delete()
        StageEntry.objects.filter(stage=stage).update(frozen_at=None)
    from soccer.fixtures import plan_fixtures

    return {"fingerprint": plan_fixtures(stage).fingerprint()}


# route -> (body for the world, built before the snapshot; extra client kwargs)
def _a_painted_range(world):
    from core.availability import digest

    return {
        "fields": [world.field.pk],
        "mode": "available",
        "dates": [world.tournament.start_date.isoformat()],
        "start": "20:00",
        "end": "21:00",
        "digests": json.dumps({str(world.field.pk): digest(world.field.availability.all())}),
    }


VALID_WRITES = {
    "tournament:stage_generate_fixtures_confirm": (_generate_fixtures, {}),
    "tournament:entry_populate_from_source": (_reset_to_source, {}),
    "tournament:calendar_paint": (_a_painted_range, {}),
    "tournament:entry_bulk_update": (_seed_one_entry, {}),
    "tournament:stage_autoplace_confirm": (_referees_needed, {}),
    "tournament:team_create": (_team_with_a_contact, {}),
    "tournament:field_edit": (_field_for_soccer_only, {}),
    "tournament:field_edit_all": (_field_for_soccer_only, {}),
    "tournament:mail_compose": (lambda w: _mail_to_a_mentor(w), {}),
    "tournament:team_follow": (_follow_a_team, {}),
    "tournament:my_notifications": (lambda w: _host_is_a_contact(w), {}),
    "tournament:notification_settings": (
        lambda w: {"reminders_enabled": "on", "batch_minutes": "10"},
        {},
    ),
    "soccer:match_result_json": (
        lambda w: {"home_goals": 1, "away_goals": 0, "version": w.match.version},
        {"content_type": "application/json"},
    ),
    "soccer:robot_photo_upload": (lambda w: {"image": _png(), "slot": "front"}, {}),
    "soccer:robot_module_register": (
        lambda w: {"mac_address": "11:22:33:44:55:66"},
        {},
    ),
    # A fresh team: the world's referee is assigned against the world's match teams.
    "tournament:referee_conflict_create": (
        lambda w: {
            "teams": [TeamFactory(league=w.referee_conflict.team.league).pk],
            "reason": "Coaches this team",
        },
        {},
    ),
    "rescue:cabinet_league": (
        lambda w: {"file": SimpleUploadedFile("handout.txt", b"hello", content_type="text/plain")},
        {},
    ),
}


@pytest.mark.parametrize("name", list(VALID_WRITES))
def test_a_valid_write_is_refused_when_archived_and_lands_when_live(name, settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    world = build_world(False)
    route = next(r for r in TOURNAMENT_ROUTES if r.name == name)
    url = url_for(route, route_kwargs(route, world, route.sports[0]))
    body, extra = VALID_WRITES[name]
    client = new_client("host", world)

    set_archived(world.tournament, True)
    data = body(world)
    snapshot = Snapshot(tmp_path)
    response = request(client, "post", url, data, **extra)
    assert response.status_code == 423
    assert snapshot.changes() == []

    set_archived(world.tournament, False)
    data = body(world)
    snapshot = Snapshot(tmp_path)
    response = request(client, "post", url, data, **extra)
    assert response.status_code < 400, crash_note(client, response) or response.status_code
    assert snapshot.changes(), f"the live {name} POST wrote nothing; the 423 above proves nothing"


# ---------------------------------------------------------------------------
# Reads that create rows the first time they run
# ---------------------------------------------------------------------------


def _drop_document_config(world):
    from rescue.documents import DocumentConfig

    DocumentConfig.objects.filter(league=world.league["rescue"]).delete()


def _drop_team_document(world):
    from rescue.documents import TeamDocument

    TeamDocument.objects.filter(profile=world.profile).delete()


def _drop_survey_answer(world):
    from rescue.surveys import SurveyAnswer

    SurveyAnswer.objects.filter(team=world.team["rescue"]).delete()


LAZY_READS = {
    "rescue:document_config": _drop_document_config,
    "rescue:team_document": _drop_team_document,
    "rescue:team_survey": _drop_survey_answer,
}


def _first_read(name, settings, tmp_path, *, archived):
    settings.MEDIA_ROOT = tmp_path
    world = build_world(False)
    LAZY_READS[name](world)
    route = next(r for r in TOURNAMENT_ROUTES if r.name == name)
    url = url_for(route, route_kwargs(route, world, route.sports[0]))
    client = new_client("host", world)
    set_archived(world.tournament, archived)
    snapshot = Snapshot(tmp_path)
    return request(client, "get", url), snapshot


def _is_read_only(name, response):
    if name in ("rescue:document_config", "materials:config"):
        return response.context["read_only"] and b"Save</button>" not in response.content
    return response.context["editable"] is False


@pytest.mark.parametrize("name", list(LAZY_READS))
def test_a_first_read_of_an_archived_tournament_creates_nothing(name, settings, tmp_path):
    """Like the inspection pages (#213): reading an archived tournament must not insert the
    rows a page normally creates on its first visit. It shows the defaults, read-only."""
    response, snapshot = _first_read(name, settings, tmp_path, archived=True)
    assert response.status_code == 200, response.status_code
    assert _is_read_only(name, response)
    assert snapshot.changes() == []


@pytest.mark.parametrize("name", list(LAZY_READS))
def test_a_first_read_of_a_live_tournament_still_creates_the_row(name, settings, tmp_path):
    response, snapshot = _first_read(name, settings, tmp_path, archived=False)
    assert response.status_code == 200, response.status_code
    assert not _is_read_only(name, response)
    assert snapshot.changes() != []


# ---------------------------------------------------------------------------
# Team portal writes, whatever the credential
# ---------------------------------------------------------------------------

_PORTAL_WRITES = sorted(
    r.name
    for r in TOURNAMENT_ROUTES
    if r.name in TOKEN and "token" in r.kwarg_names and unsafe_methods(r.view)
)


def _contact_client(world):
    """A signed-in account that is a contact of the rescue team, with no staff role."""
    from django.test import Client

    from core.tests.factories import UserFactory

    user = UserFactory()
    world.team["rescue"].contacts.create(email=user.email, kind="mentor")
    client = Client(raise_request_exception=False)
    client.force_login(user)
    return client


@pytest.mark.parametrize("name", _PORTAL_WRITES)
@pytest.mark.parametrize("credential", ["link", "staff account", "contact account"])
def test_a_portal_write_is_locked_for_every_credential(name, credential, settings, tmp_path):
    """A team's private link, or ``account`` for a signed-in staff member or contact (#359):
    either way an archived tournament takes no portal write, and the live one lets it in."""
    settings.MEDIA_ROOT = tmp_path
    world = build_world(False)
    route = next(r for r in TOURNAMENT_ROUTES if r.name == name)
    kwargs = route_kwargs(route, world, route.sports[0])
    if credential == "contact account":
        client = _contact_client(world)
    else:
        client = new_client("host", world)
    if credential != "link":
        kwargs["token"] = "account"
    url = url_for(route, kwargs)

    set_archived(world.tournament, True)
    snapshot = Snapshot(tmp_path)
    response = request(client, "post", url)
    assert response.status_code == 423, response.status_code
    assert snapshot.changes() == []

    set_archived(world.tournament, False)
    response = request(client, "post", url)
    assert response.status_code not in (404, 423), response.status_code


# ---------------------------------------------------------------------------
# Public pages with a write: the view's own permission check comes before the lock
# ---------------------------------------------------------------------------

# Writes open to every visitor on purpose: following a team is the feature. Their archived
# answer (423, nothing written) is tested in test_notifications_follow.py.
_OPEN_TO_VISITORS = {"tournament:team_follow"}
# A page that is a form for its writer: an empty POST is a validation error, not a redirect.
_FORM_PAGES = {"tournament:referee_detail"}

# An empty POST to these answers with the form's own 400 instead of a redirect: the page is the
# edit form of the field (DET-1).
_EMPTY_POST_OK = {"tournament:field_detail": 400, "tournament:field_detail_all": 400}

_PUBLIC_WRITES = sorted(
    r.name
    for r in TOURNAMENT_ROUTES
    if issubclass(r.view, PublicOrMemberMixin)
    and unsafe_methods(r.view)
    and r.name not in _OPEN_TO_VISITORS
)


@pytest.mark.parametrize("name", _PUBLIC_WRITES)
@pytest.mark.parametrize("public", [True, False], ids=["public", "private"])
def test_a_public_write_keeps_its_403_when_archived(name, public, settings, tmp_path):
    """A visitor (or member) without the role gets the page's 403, archived or not; the
    authorised writer gets 423 only when archived."""
    settings.MEDIA_ROOT = tmp_path
    world = build_world(public)
    route = next(r for r in TOURNAMENT_ROUTES if r.name == name)
    url = url_for(route, route_kwargs(route, world, route.sports[0]))
    visitor = new_client("anon" if public else "viewer", world)
    writer = new_client("host", world)

    for archived in (False, True):
        set_archived(world.tournament, archived)
        snapshot = Snapshot(tmp_path)
        assert request(visitor, "post", url).status_code == 403
        assert snapshot.changes() == []
        expected = 400 if name in _FORM_PAGES else _EMPTY_POST_OK.get(name, 302)
        assert request(writer, "post", url).status_code == (423 if archived else expected)
