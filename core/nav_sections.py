"""Which sidebar section a tournament-scoped page belongs to.

One table, read by ``core.context_processors.nav``, so the topbar crumb and the highlighted
sidebar item agree on every nested page. ``landing`` must be reversible from the tournament
slug alone; sections without such a page (fields, inspection) carry ``None`` and render as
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
_RESCUE = Section("rescue", "Rescue", "rescue:landing")
_MY_REVIEWS = Section("my_reviews", "My reviews", "rescue:my_reviews")
_STAFF = Section("staff", "Users & roles", "tournament:staff_roles")
_MAIL = Section("mail", "Mail", "tournament:mail_sent_log")
_ACTIVITY = Section("activity", "Activity", "tournament:activity")
_FIELDS = Section("fields", "Fields", None)
_INSPECTION = Section("inspection", "Inspection", None)
_RESULTS = Section("results", "Enter results", "soccer:results_entry")
_SETTINGS = Section("settings", "Settings", "tournament:edit")
# Same crumb as their parent, but a nested sidebar item (league, stage) is the active one.
_LEAGUE_PAGE = Section("league_page", "Leagues", "tournament:league_list")
_RESCUE_STAGE = Section("rescue_stage", "Rescue", "rescue:landing")

# Exact names that their prefix would file under the wrong section.
_EXACT: dict[str, Section] = {
    "tournament:dashboard": _DASHBOARD,
    "tournament:catigoal_refresh": _DASHBOARD,
    "tournament:edit": _SETTINGS,
    "tournament:delete": _SETTINGS,
    "tournament:schedule_settings": _SETTINGS,
    "tournament:my_matches": _MY_MATCHES,
    "tournament:staff_roles": _STAFF,
    "tournament:activity": _ACTIVITY,
    "rescue:my_reviews": _MY_REVIEWS,
    "tournament:league_detail": _LEAGUE_PAGE,
    "soccer:stage_progress": _LEAGUE_PAGE,
    "soccer:stage_standings": _LEAGUE_PAGE,
    "rescue:stage": _RESCUE_STAGE,
    "soccer:results_entry": _RESULTS,
    "soccer:dashboard_jump_to_match": _RESULTS,
}

# No prefix here is a prefix of another, so order does not matter.
_PREFIXES: tuple[tuple[str, Section], ...] = (
    ("tournament:league_", _LEAGUES),
    ("tournament:stage_", _LEAGUES),
    ("tournament:entry_", _LEAGUES),
    ("tournament:team_", _TEAMS),
    ("tournament:referee_", _REFEREES),
    ("tournament:volunteer_", _VOLUNTEERS),
    ("tournament:mail_", _MAIL),
    ("rescue:", _RESCUE),
    # Field time windows, not referee ones (those are ``referee_availability_*``).
    ("tournament:field_", _FIELDS),
    ("tournament:availability_", _FIELDS),
    ("soccer:inspection_", _INSPECTION),
    ("soccer:robot_", _INSPECTION),
    ("soccer:stage_", _LEAGUES),
    ("soccer:league_", _LEAGUES),
    ("soccer:advance_", _LEAGUES),
    ("soccer:match_", _LEAGUES),
    ("soccer:next_matches", _LEAGUES),
)


def resolve_section(view_name: str | None) -> Section | None:
    if not view_name:
        return None
    if view_name in _EXACT:
        return _EXACT[view_name]
    for prefix, section in _PREFIXES:
        if view_name.startswith(prefix):
            return section
    return None
