"""Which sidebar section a tournament-scoped page belongs to.

One table, read by ``core.web.context_processors.nav``, so the topbar crumb and the highlighted
sidebar item agree on every nested page. ``landing`` must be reversible from the tournament
slug alone; sections without such a page for everyone who reaches them (volunteer request)
carry ``None`` and render as plain text. People lands on Everyone, which every caller of a
People page may open (a sport's committee sees its own sport there).
"""

from typing import NamedTuple

from django.utils.translation import gettext_noop

from inspection.sports import view_prefixes


class Section(NamedTuple):
    key: str
    label: str  # English; the trail shows ``gettext(label)``
    landing: str | None


_DASHBOARD = Section("dashboard", gettext_noop("Dashboard"), "tournament:dashboard")
# The list sends those who manage leagues to Choose leagues, everyone else to the dashboard.
_LEAGUES = Section("leagues", gettext_noop("Leagues"), "tournament:league_list")
_TEAMS = Section("teams", gettext_noop("Teams"), "tournament:team_list_all")
_REFEREES = Section("referees", gettext_noop("Referees"), "tournament:referee_list")
_MY_MATCHES = Section("my_matches", gettext_noop("My schedule"), "tournament:my_matches")
_MY_REVIEWS = Section("my_reviews", gettext_noop("My reviews"), "documents:my_reviews")
_MY_INTERVIEWS = Section("my_interviews", gettext_noop("My interviews"), "interviews:my_interviews")
_PEOPLE = Section("people", gettext_noop("People"), "tournament:people")
_VOLUNTEER_FORM = Section("volunteer_form", gettext_noop("Volunteer"), None)
_RESCUE = Section("rescue", "Rescue", "rescue:landing")  # not translated
_SOCCER = Section("soccer", "Soccer", "soccer:landing")  # not translated
_ONSTAGE = Section("onstage", "OnStage", "onstage:landing")  # not translated
_DOCUMENTS = Section("documents", gettext_noop("Documents"), "documents:hub")
_CABINET = Section("cabinet", gettext_noop("Cabinet"), "cabinet:browse")
_MAIL = Section("mail", gettext_noop("Messages"), "tournament:mail_outgoing")
_ACTIVITY = Section("activity", gettext_noop("Activity"), "tournament:activity")
_FIELDS = Section("fields", gettext_noop("Fields & rooms"), "tournament:locations")
_DISPLAYS = Section("displays", gettext_noop("Displays"), "tournament:screens")
_INSPECTION = Section("inspection", gettext_noop("Inspection"), "inspection:hub")
_INTERVIEWS = Section("interviews", gettext_noop("Interviews"), "interviews:hub")
_MODULES = Section("modules", gettext_noop("Modules"), "soccer:modules")
_RESULTS = Section("results", gettext_noop("Enter results"), "soccer:results_entry")
_SETTINGS = Section("settings", gettext_noop("Settings"), "tournament:edit")
_CALENDAR = Section("calendar", gettext_noop("Calendar"), "tournament:calendar")

# Exact names that their prefix would file under the wrong section.
_EXACT: dict[str, Section] = {
    "tournament:dashboard": _DASHBOARD,
    "tournament:catigoal_refresh": _DASHBOARD,
    "tournament:edit": _SETTINGS,
    "tournament:delete": _SETTINGS,
    "tournament:archive": _SETTINGS,
    "tournament:archive_delete_kept": _SETTINGS,
    "tournament:schedule_settings": _SETTINGS,
    "tournament:my_matches": _MY_MATCHES,
    "documents:my_reviews": _MY_REVIEWS,
    # The interviewer's pages: My interviews and the score form of one team.
    "interviews:my_interviews": _MY_INTERVIEWS,
    "interviews:score": _MY_INTERVIEWS,
    "interviews:score_save": _MY_INTERVIEWS,
    "interviews:score_submit": _MY_INTERVIEWS,
    "interviews:score_conflict": _MY_INTERVIEWS,
    "interviews:score_ask_reopen": _MY_INTERVIEWS,
    "soccer:modules": _MODULES,
    "soccer:module_edit": _MODULES,
    "soccer:module_delete": _MODULES,
    "tournament:volunteer_form": _VOLUNTEER_FORM,
    "tournament:volunteer_checklist": _VOLUNTEER_FORM,
    "tournament:volunteer_accommodation": _VOLUNTEER_FORM,
    "tournament:volunteer_retract": _VOLUNTEER_FORM,
    "tournament:activity": _ACTIVITY,
    "soccer:results_entry": _RESULTS,
    "soccer:dashboard_jump_to_match": _RESULTS,
    "soccer:landing": _SOCCER,
    "soccer:schedule": _SOCCER,
    "soccer:people": _SOCCER,
    "tournament:join_links": _PEOPLE,
    "tournament:join_link_settings": _PEOPLE,
    "tournament:join_warning_done": _PEOPLE,
    "soccer:match_schedule": _SOCCER,  # the Schedule tool's page of one match
}

# The longest matching prefix wins (``tournament:team_event_`` over ``tournament:team_``).
_PREFIXES: tuple[tuple[str, Section], ...] = (
    ("tournament:setup", _DASHBOARD),
    ("tournament:league_", _LEAGUES),
    ("tournament:stage_", _LEAGUES),
    ("tournament:entry_", _LEAGUES),
    ("tournament:team_event_", _CALENDAR),  # events are made on, and shown in, the Calendar (W-8)
    ("tournament:team_", _TEAMS),
    ("tournament:referee_", _REFEREES),
    ("tournament:people", _PEOPLE),
    ("tournament:person_", _PEOPLE),
    ("tournament:role", _PEOPLE),
    ("tournament:qualification", _PEOPLE),
    ("tournament:application", _PEOPLE),
    ("tournament:onsite", _PEOPLE),
    ("tournament:registration", _PEOPLE),
    ("tournament:visa_letters", _PEOPLE),
    ("tournament:accommodation", _PEOPLE),
    ("tournament:mail_", _MAIL),
    ("tournament:notification_", _MAIL),
    ("tournament:calendar", _CALENDAR),
    ("tournament:event_categor", _CALENDAR),
    ("tournament:ical_", _CALENDAR),
    ("rescue:", _RESCUE),
    ("onstage:", _ONSTAGE),
    ("tournament:field_", _FIELDS),
    ("tournament:screen", _DISPLAYS),  # the Displays page and its forms
    ("soccer:award_", _SOCCER),
    ("soccer:ranking_", _SOCCER),
    ("soccer:stage_", _LEAGUES),
    ("soccer:league_", _LEAGUES),
    ("soccer:advance_", _LEAGUES),
    # A match page is the results desk's form for one match.
    ("soccer:match_", _RESULTS),
    ("soccer:next_matches", _LEAGUES),
)


# Pages every sport shares: they follow the sport (``?sport=`` or the page's league); without one
# they belong to the tournament-level entry. ``SHARED_VIEWS`` are single shared pages of another
# namespace (Fields & rooms: each sport's sidebar group opens it on its own fields).
SHARED_NAMESPACES = ("documents", "cabinet", "inspection", "interviews")
SHARED_VIEWS = ("tournament:locations",)
_SHARED: tuple[tuple[str, Section], ...] = (
    ("documents:", _DOCUMENTS),
    ("cabinet:", _CABINET),
    ("inspection:", _INSPECTION),
    ("interviews:", _INTERVIEWS),
    ("tournament:locations", _FIELDS),
)
_BY_SPORT = {"rescue": _RESCUE, "soccer": _SOCCER, "onstage": _ONSTAGE}


def resolve_section(view_name: str | None, sport: str | None = None) -> Section | None:
    if not view_name:
        return None
    if view_name in _EXACT:
        return _EXACT[view_name]
    for prefix, section in _SHARED:
        if view_name.startswith(prefix):
            return _BY_SPORT.get(sport, section)
    matching = [(p, s) for p, s in _PREFIXES if view_name.startswith(p)]
    # The inspection pages a sport's own app provides (soccer's modules, surplus robots, robot
    # module actions), read from its hooks: they register after this module is imported.
    matching += [(p, _INSPECTION) for p in view_prefixes() if view_name.startswith(p)]
    return max(matching, key=lambda pair: len(pair[0]))[1] if matching else None
