"""Which sidebar section a tournament-scoped page belongs to.

One table, read by ``core.context_processors.nav``, so the topbar crumb and the highlighted
sidebar item agree on every nested page. ``landing`` must be reversible from the tournament
slug alone; sections without such a page (inspection) carry ``None`` and render as
plain text.
"""

from typing import NamedTuple


class Section(NamedTuple):
    key: str
    label: str
    landing: str | None


_DASHBOARD = Section("dashboard", "Dashboard", "tournament:dashboard")
_LEAGUES = Section("leagues", "Leagues", "tournament:league_list")
_TEAMS = Section("teams", "Teams", "tournament:team_list_all")
_REFEREES = Section("referees", "Referees", "tournament:referee_list")
_MY_MATCHES = Section("my_matches", "My matches", "tournament:my_matches")
_VOLUNTEERS = Section("volunteers", "Volunteers", "tournament:volunteer_list")
_VOLUNTEER_REQUEST = Section("volunteer_request", "Volunteer", None)
_RESCUE = Section("rescue", "Rescue", "rescue:landing")
_SOCCER = Section("soccer", "Soccer", "soccer:landing")
_MY_REVIEWS = Section("my_reviews", "My reviews", "rescue:my_reviews")
_MY_MATERIAL_REVIEWS = Section(
    "my_material_reviews", "My materials reviews", "materials:my_reviews"
)
_STAFF = Section("staff", "Users & roles", "tournament:staff_roles")
_MAIL = Section("mail", "Mail", "tournament:mail_sent_log")
_ACTIVITY = Section("activity", "Activity", "tournament:activity")
_FIELDS = Section("fields", "Fields", "tournament:field_list_all")
_INSPECTION = Section("inspection", "Inspection", None)
_RESULTS = Section("results", "Enter results", "soccer:results_entry")
_SETTINGS = Section("settings", "Settings", "tournament:edit")
_CALENDAR = Section("calendar", "Calendar", "tournament:calendar")
_EVENT_BLOCKS = Section("event_blocks", "Event blocks", "tournament:event_block_list")
_TEAM_EVENTS = Section("team_events", "Team events", "tournament:team_event_list")

# Exact names that their prefix would file under the wrong section.
_EXACT: dict[str, Section] = {
    "tournament:dashboard": _DASHBOARD,
    "tournament:catigoal_refresh": _DASHBOARD,
    "tournament:edit": _SETTINGS,
    "tournament:delete": _SETTINGS,
    "tournament:schedule_settings": _SETTINGS,
    "tournament:my_matches": _MY_MATCHES,
    "tournament:volunteer_request": _VOLUNTEER_REQUEST,
    "tournament:staff_roles": _STAFF,
    "tournament:activity": _ACTIVITY,
    "rescue:my_reviews": _MY_REVIEWS,
    "materials:my_reviews": _MY_MATERIAL_REVIEWS,
    "soccer:results_entry": _RESULTS,
    "soccer:dashboard_jump_to_match": _RESULTS,
    "soccer:landing": _SOCCER,
    "soccer:volunteers": _SOCCER,
}

# The longest matching prefix wins (``tournament:team_event_`` over ``tournament:team_``).
_PREFIXES: tuple[tuple[str, Section], ...] = (
    ("tournament:setup", _DASHBOARD),
    ("tournament:league_", _LEAGUES),
    ("tournament:stage_", _LEAGUES),
    ("tournament:entry_", _LEAGUES),
    ("tournament:team_event_", _TEAM_EVENTS),
    ("tournament:team_", _TEAMS),
    ("tournament:referee_", _REFEREES),
    ("tournament:volunteer_", _VOLUNTEERS),
    ("tournament:mail_", _MAIL),
    ("tournament:notification_", _MAIL),
    ("tournament:calendar", _CALENDAR),
    ("tournament:event_block_", _EVENT_BLOCKS),
    ("tournament:ical_", _EVENT_BLOCKS),
    ("tournament:calendar_feed", _EVENT_BLOCKS),
    ("rescue:", _RESCUE),
    ("materials:", _SOCCER),
    # Field time windows, not referee ones (those are ``referee_availability_*``).
    ("tournament:field_", _FIELDS),
    ("tournament:availability_", _FIELDS),
    ("soccer:inspection_", _INSPECTION),
    ("soccer:robot_", _INSPECTION),
    ("soccer:stage_", _LEAGUES),
    ("soccer:league_", _LEAGUES),
    ("soccer:advance_", _LEAGUES),
    # A match page is the results desk's form for one match.
    ("soccer:match_", _RESULTS),
    ("soccer:next_matches", _LEAGUES),
)


def resolve_section(view_name: str | None) -> Section | None:
    if not view_name:
        return None
    if view_name in _EXACT:
        return _EXACT[view_name]
    matching = [(p, s) for p, s in _PREFIXES if view_name.startswith(p)]
    return max(matching, key=lambda pair: len(pair[0]))[1] if matching else None
