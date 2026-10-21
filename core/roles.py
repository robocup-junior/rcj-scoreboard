"""Hardcoded staff roles and the capabilities they hold.

Roles are fixed in code on purpose (2026-10-13 meeting, #280): views guard on a
:class:`Cap`, never on a role name, and a host can only hand out roles from this
list. Every staff role belongs to rescue or soccer. A soccer role is granted for all
of soccer or one soccer league; a rescue role for all of rescue or one rescue
sub-league (Line, Maze, Simulation), never one league (:class:`core.models.StaffGrant`).

Who holds what, outside this list: site admins, region admins of the tournament's
region and tournament hosts hold every capability in every sport. The old
tournament-wide EDITOR membership is gone (migration ``core/0026``): it became a
sport-wide Rescue judge plus a sport-wide Scorekeeper.
"""

from dataclasses import dataclass
from enum import StrEnum


class Sport(StrEnum):
    SOCCER = "soccer"
    RESCUE = "rescue"


class Cap(StrEnum):
    """One thing a page or button needs. Names read ``area.object.verb``."""

    # Generic, read in the sport of the league (or page) being checked.
    LEAGUE_CONFIGURE = "league.configure"  # league settings, stages, entries, teams
    TEAMS_PII_VIEW = "teams.pii.view"  # team member names, emails
    SCHEDULE_VIEW = "schedule.view"  # internal schedule, run list, stage progress
    SCHEDULE_EDIT = "schedule.edit"  # generate fixtures / schedules, delete runs
    RESULTS_ENTER = "results.enter"  # score matches and runs, judge screens
    RESULTS_CORRECT = "results.correct"  # change signed runs, reopen finished matches
    RANKING_VIEW_UNDISCLOSED = "ranking.view_undisclosed"
    REFEREES_MANAGE = "referees.manage"  # referee roster, availability, assignments
    STAFF_GRANT = "staff.grant"  # Users & roles panel: grant non-committee roles

    # Rescue only.
    RESCUE_FIELDS_VIEW = "rescue.fields.view"  # rounds and fields list
    RESCUE_MAPS_VIEW_READY = "rescue.maps.view_ready"  # finished maps, read-only
    RESCUE_MAPS_VIEW_DRAFTS = "rescue.maps.view_drafts"
    RESCUE_MAPS_EDIT = "rescue.maps.edit"  # create, edit, import, delete maps
    RESCUE_DOCS_CONFIGURE = "rescue.documents.configure"  # document + review setup
    RESCUE_DOCS_REVIEW = "rescue.documents.review"  # review queue and form
    RESCUE_TEAM_SERVICES = "rescue.team_services"  # cabinet, reservations, surveys

    # Soccer only.
    SOCCER_INSPECT = "soccer.inspect"  # robot inspection desk


GENERIC_CAPS = frozenset(
    {
        Cap.LEAGUE_CONFIGURE,
        Cap.TEAMS_PII_VIEW,
        Cap.SCHEDULE_VIEW,
        Cap.SCHEDULE_EDIT,
        Cap.RESULTS_ENTER,
        Cap.RESULTS_CORRECT,
        Cap.RANKING_VIEW_UNDISCLOSED,
        Cap.REFEREES_MANAGE,
        Cap.STAFF_GRANT,
    }
)
RESCUE_CAPS = frozenset(c for c in Cap if c.value.startswith("rescue."))
SOCCER_CAPS = frozenset(c for c in Cap if c.value.startswith("soccer."))
# Capabilities that make a league part of someone's work. Reviewing alone does not:
# reviewers reach their documents through "My reviews".
WORK_CAPS = frozenset(Cap) - {Cap.RESCUE_DOCS_REVIEW}

CAP_LABELS: dict[Cap, str] = {
    Cap.LEAGUE_CONFIGURE: "Set up leagues, stages, entries and teams",
    Cap.TEAMS_PII_VIEW: "See team members and contacts",
    Cap.SCHEDULE_VIEW: "See the internal schedule and run list",
    Cap.SCHEDULE_EDIT: "Generate and change schedules",
    Cap.RESULTS_ENTER: "Enter scores",
    Cap.RESULTS_CORRECT: "Correct signed results, reopen matches",
    Cap.RANKING_VIEW_UNDISCLOSED: "See rankings before they are disclosed",
    Cap.REFEREES_MANAGE: "Manage referees and assign them",
    Cap.STAFF_GRANT: "Grant the sport's other roles",
    Cap.RESCUE_FIELDS_VIEW: "See rounds and fields",
    Cap.RESCUE_MAPS_VIEW_READY: "See finished maps (read-only)",
    Cap.RESCUE_MAPS_VIEW_DRAFTS: "See draft maps",
    Cap.RESCUE_MAPS_EDIT: "Create and edit maps",
    Cap.RESCUE_DOCS_CONFIGURE: "Set up documents and reviews",
    Cap.RESCUE_DOCS_REVIEW: "Review assigned team documents",
    Cap.RESCUE_TEAM_SERVICES: "Manage cabinet, reservations and surveys",
    Cap.SOCCER_INSPECT: "Inspect robots",
}


@dataclass(frozen=True)
class Role:
    key: str  # stored in StaffGrant.role, e.g. "rescue.judge"
    sport: Sport
    label: str
    summary: str  # one line for the Users & roles panel
    caps: frozenset[Cap]
    committee: bool = False  # committee roles are granted by hosts only
    whole_sport: bool = False  # granted for the whole sport only, never narrower

    @property
    def league_grants(self) -> bool:
        """Whether one league can be granted; rescue grants go by sub-league instead."""
        return self.sport != Sport.RESCUE and not self.whole_sport

    def __post_init__(self):
        foreign = (SOCCER_CAPS if self.sport == Sport.RESCUE else RESCUE_CAPS) & self.caps
        if foreign:
            raise ValueError(f"{self.key} holds another sport's capabilities: {sorted(foreign)}")


_RESCUE_ALL = GENERIC_CAPS | RESCUE_CAPS
_SOCCER_ALL = GENERIC_CAPS | SOCCER_CAPS

ROLES: dict[str, Role] = {
    r.key: r
    for r in [
        Role(
            "rescue.committee",
            Sport.RESCUE,
            "Rescue committee",
            "Runs rescue: leagues, schedules, maps, documents, cabinet, reservations, surveys, "
            "results; grants rescue roles.",
            _RESCUE_ALL,
            committee=True,
            whole_sport=True,
        ),
        Role(
            "rescue.judge",
            Sport.RESCUE,
            "Rescue judge",
            "Scores runs on the judge screen (it shows the run's map); sees the run list.",
            # No map or field pages: the judge screen renders the run's map itself.
            frozenset({Cap.RESULTS_ENTER, Cap.SCHEDULE_VIEW}),
        ),
        Role(
            "rescue.field_builder",
            Sport.RESCUE,
            "Field builder",
            "Builds fields from finished maps (read-only, no drafts); sees fields and schedule.",
            frozenset({Cap.SCHEDULE_VIEW, Cap.RESCUE_FIELDS_VIEW, Cap.RESCUE_MAPS_VIEW_READY}),
        ),
        Role(
            "rescue.map_designer",
            Sport.RESCUE,
            "Map designer",
            "Creates and edits maps, drafts included; marks them ready for the field builders.",
            frozenset(
                {
                    Cap.RESCUE_MAPS_VIEW_READY,
                    Cap.RESCUE_MAPS_VIEW_DRAFTS,
                    Cap.RESCUE_MAPS_EDIT,
                }
            ),
        ),
        Role(
            "rescue.reviewer",
            Sport.RESCUE,
            "Document reviewer",
            "Reviews the team documents assigned to them in every rescue league (My reviews).",
            frozenset({Cap.RESCUE_DOCS_REVIEW}),
            whole_sport=True,
        ),
        Role(
            "soccer.committee",
            Sport.SOCCER,
            "Soccer committee",
            "Runs soccer: leagues, fixtures, referees, inspection, results; grants soccer roles.",
            _SOCCER_ALL,
            committee=True,
            whole_sport=True,
        ),
        Role(
            "soccer.scorekeeper",
            Sport.SOCCER,
            "Scorekeeper",
            "Results desk: enters and corrects unsigned match results for every match.",
            frozenset({Cap.RESULTS_ENTER, Cap.SCHEDULE_VIEW}),
        ),
        Role(
            "soccer.referee_coordinator",
            Sport.SOCCER,
            "Referee coordinator",
            "Keeps the referee roster and availability; assigns referees to matches.",
            frozenset({Cap.REFEREES_MANAGE, Cap.SCHEDULE_VIEW}),
        ),
        Role(
            "soccer.inspector",
            Sport.SOCCER,
            "Robot inspector",
            "Runs the inspection desk: scans robots, records checks, modules and photos.",
            # The inspection desk is its own page; no stage progress needed.
            frozenset({Cap.SOCCER_INSPECT}),
        ),
    ]
}

REVIEWER_ROLE = "rescue.reviewer"

# Roles that never narrow below their sport; StaffGrant enforces it with a CheckConstraint
# (migration core/0025 spells the keys out: changing whole_sport needs a new migration).
WHOLE_SPORT_ROLE_KEYS = tuple(key for key, role in ROLES.items() if role.whole_sport)

# Rescue sub-leagues a grant can cover ("all Simulation leagues"), keyed like
# StaffGrant.subleague; a league's group comes from rescue.RescueLeagueConfig.subleague.
RESCUE_GROUPS: dict[str, str] = {"line": "Line", "maze": "Maze", "simulation": "Simulation"}
# RescueLeagueConfig.subleague value -> group; must list every choice of that field.
RESCUE_GROUP_OF: dict[str, str] = {
    "line": "line",
    "line_entry": "line",
    "maze": "maze",
    "maze_entry": "maze",
    "simulation": "simulation",
}


def roles_for_sport(sport: str) -> list[Role]:
    return [r for r in ROLES.values() if r.sport == sport]
