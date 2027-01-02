"""Hardcoded staff roles and the capabilities they hold.

Roles are fixed in code on purpose (2026-10-13 meeting, #280): views guard on a
:class:`Cap`, never on a role name, and a host can only hand out roles from this
list. Every staff role belongs to rescue, soccer or onstage and covers the whole sport
(held through a :class:`core.people.models.Role` whose ``permission`` is its key).

Who holds what, outside this list: site admins, region admins of the tournament's
region and tournament hosts hold every capability in every sport. The old
tournament-wide EDITOR membership is gone (migration ``core/0026``): former editors
got a Rescue judge grant (no rights yet, only tournament visibility); the soccer
Scorekeeper grant went to the Soccer committee, which runs the results desk.

Referees are not here: the referee role carries no permission set (``Role.is_referee``). A
referee edits the results of their own assigned matches through their referee add-on, nothing
more; results entry for every match and the teams' contact details are the Soccer committee's.
"""

from dataclasses import dataclass
from enum import StrEnum

from django.utils.translation import gettext_lazy as _


class Sport(StrEnum):
    SOCCER = "soccer"
    RESCUE = "rescue"
    ONSTAGE = "onstage"

    @property
    def label(self) -> str:
        return "OnStage" if self is Sport.ONSTAGE else self.value.title()  # not translated


#: The kinds of league as pickers and tables list them: Rescue, OnStage, then Soccer (VA-05).
#: Declaration order of ``Sport`` is kept for what is stored.
SPORTS_ORDERED = (Sport.RESCUE, Sport.ONSTAGE, Sport.SOCCER)


class Cap(StrEnum):
    """One thing a page or button needs. Names read ``area.object.verb``."""

    # Generic, read in the sport of the league (or page) being checked.
    LEAGUE_CONFIGURE = "league.configure"  # league settings, stages, entries, teams, maps, fields
    TEAMS_PII_VIEW = "teams.pii.view"  # team member names, emails
    TEAMS_AFFILIATION_VIEW = "teams.affiliation.view"  # team school / region (not public)
    TEAMS_REACH_VIEW = "teams.reach.view"  # contacts' Discord handle and phone, not their emails
    SCHEDULE_VIEW = "schedule.view"  # internal schedule, run list, stage progress
    SCHEDULE_EDIT = "schedule.edit"  # generate fixtures / schedules, delete runs
    RESULTS_ENTER = "results.enter"  # score matches and runs, judge screens
    RESULTS_CORRECT = "results.correct"  # change signed runs, reopen finished matches
    RANKING_VIEW = "ranking.view"  # the internal Rescue stage rankings
    REFEREES_MANAGE = "referees.manage"  # referee roster, availability, assignments
    STAFF_GRANT = "staff.grant"  # People: grant non-committee roles
    VOLUNTEERS_MANAGE = "volunteers.manage"  # the sport's People tool and their roles
    SCREENS_MANAGE = (
        "screens.manage"  # displays, TVs and TV groups that show only the sport's leagues
    )

    # Team documents (soccer TDP, poster, video, journal; Rescue and OnStage documents).
    DOCS_CONFIGURE = "documents.configure"  # material + review setup
    DOCS_REVIEW = "documents.review"  # My reviews and the review form

    # Every sport (#402): the Cabinet is for the teams of any league.
    TEAM_RESOURCES = "teams.resources"  # cabinet files

    # Robot inspection, read in the sport of the league (soccer and rescue).
    INSPECTION_RECORD = "inspection.record"  # team inspection page: checks, photos, rename
    INSPECTION_OVERRIDE = "inspection.override"  # clear open conditions

    # Team interviews, read in the sport of the league (soccer and rescue).
    INTERVIEWS_CONFIGURE = "interviews.configure"  # interviews, assignments, every score
    INTERVIEW_SCORE = "interviews.score"  # My interviews and the score form

    # Soccer only.
    SOCCER_MODULES_MANAGE = "soccer.modules.manage"  # register, edit, delete modules

    # Generic mail, held by both committees; hosts see every sport.
    MAIL_SEND = "mail.send"  # compose, sent log, email detail (teams of the sport)
    MAIL_TEMPLATES_MANAGE = "mail.templates.manage"  # the tournament's mail templates

    # Host only (``TOURNAMENT_CAPS``): no staff role holds these.
    TOURNAMENT_SETTINGS = "tournament.settings"  # edit / delete tournament, schedule settings
    TOURNAMENT_LEAGUES_MANAGE = "tournament.leagues.manage"  # create, delete, reorder leagues
    TOURNAMENT_FIELDS_MANAGE = "tournament.fields.manage"  # fields and availability windows
    TOURNAMENT_CATIGOAL_REFRESH = "tournament.catigoal.refresh"  # re-sync from CatiGoal
    TOURNAMENT_MAPS_COPY = "tournament.maps.copy"  # rescue map Save As
    TOURNAMENT_HOSTS_MANAGE = "tournament.hosts.manage"  # add / remove hosts
    TOURNAMENT_ACTIVITY_VIEW = "tournament.activity.view"  # activity log and its CSV export
    TOURNAMENT_REFEREE_CONFLICT_REASONS = "tournament.referees.conflict_reasons"  # why, per team
    TOURNAMENT_VOLUNTEERS_MANAGE = "tournament.volunteers.manage"  # volunteer manager (PII)


SOCCER_CAPS = frozenset(c for c in Cap if c.value.startswith("soccer."))
# Host-only: whole-tournament setup. Committees never hold these; hosts and admins hold every Cap.
TOURNAMENT_CAPS = frozenset(c for c in Cap if c.value.startswith("tournament."))

CAP_LABELS: dict[Cap, str] = {
    Cap.LEAGUE_CONFIGURE: _("Set up leagues, stages, entries, teams, maps and fields"),
    Cap.TEAMS_PII_VIEW: _("See team members and contacts"),
    Cap.TEAMS_AFFILIATION_VIEW: _("See each team's school and region"),
    Cap.TEAMS_REACH_VIEW: _("See contacts' Discord handles and phone numbers"),
    Cap.SCHEDULE_VIEW: _("See the internal schedule and run list"),
    Cap.SCHEDULE_EDIT: _("Generate and change schedules"),
    Cap.RESULTS_ENTER: _("Enter scores"),
    Cap.RESULTS_CORRECT: _("Correct signed results, reopen matches"),
    Cap.RANKING_VIEW: _("See the internal stage rankings"),
    Cap.REFEREES_MANAGE: _("Manage referees and assign them"),
    Cap.STAFF_GRANT: _("Grant the sport's other roles"),
    Cap.VOLUNTEERS_MANAGE: _("See and assign the sport's volunteers"),
    Cap.SCREENS_MANAGE: _("Set up the displays of their leagues"),
    Cap.DOCS_CONFIGURE: _("Set up documents and reviews"),
    Cap.DOCS_REVIEW: _("Review assigned team documents"),
    Cap.TEAM_RESOURCES: _("Manage the Cabinet"),
    Cap.INSPECTION_RECORD: _("Inspect robots and take their photos"),
    Cap.INSPECTION_OVERRIDE: _("Clear open conditions of an inspection"),
    Cap.INTERVIEWS_CONFIGURE: _("Set up interviews, assign interviewers and read their scores"),
    Cap.INTERVIEW_SCORE: _("Score the team interviews assigned to them"),
    Cap.SOCCER_MODULES_MANAGE: _("Register, edit and delete communication modules"),
    Cap.MAIL_SEND: _("Email teams of the sport and read the outgoing messages"),
    Cap.MAIL_TEMPLATES_MANAGE: _("Create, edit and delete message templates"),
    Cap.TOURNAMENT_SETTINGS: _("Change or delete the tournament and its schedule settings"),
    Cap.TOURNAMENT_LEAGUES_MANAGE: _("Create, delete and reorder leagues"),
    Cap.TOURNAMENT_FIELDS_MANAGE: _("Create and change fields and their availability"),
    Cap.TOURNAMENT_CATIGOAL_REFRESH: _("Re-sync the tournament from CatiGoal"),
    Cap.TOURNAMENT_MAPS_COPY: _("Copy rescue maps (Save As) into other tournaments"),
    Cap.TOURNAMENT_HOSTS_MANAGE: _("Add and remove organizers"),
    Cap.TOURNAMENT_ACTIVITY_VIEW: _("See every change made in the tournament"),
    Cap.TOURNAMENT_REFEREE_CONFLICT_REASONS: _(
        "See and edit why a referee has a conflict of interest with a team"
    ),
    Cap.TOURNAMENT_VOLUNTEERS_MANAGE: _("Manage volunteers, their roles and imports"),
}


@dataclass(frozen=True)
class Role:
    key: str  # stored in Role.permission, e.g. "rescue.judge"
    sport: Sport
    #: Stored as the role's name and matched by the import, so it stays English; pages show it
    #: through ``core.people.names.shown_role_name``.
    label: str
    summary: str  # one line on the People pages, translated
    caps: frozenset[Cap]
    committee: bool = False  # committee roles are granted by hosts only

    @property
    def display_label(self) -> str:
        """The label with its sport in front ("Rescue: Document reviewer"), unless the label
        already starts with the sport's name ("Soccer committee")."""
        sport = self.sport.label
        return self.label if self.label.startswith(sport) else f"{sport}: {self.label}"

    def __post_init__(self):
        foreign = SOCCER_CAPS & self.caps if self.sport != Sport.SOCCER else frozenset()
        if foreign:
            raise ValueError(f"{self.key} holds another sport's capabilities: {sorted(foreign)}")


_RESCUE_ALL = frozenset(Cap) - SOCCER_CAPS - TOURNAMENT_CAPS
_SOCCER_ALL = frozenset(Cap) - TOURNAMENT_CAPS
_ONSTAGE_ALL = frozenset(Cap) - SOCCER_CAPS - TOURNAMENT_CAPS

# A new key becomes a role of every tournament created afterwards; existing tournaments need a
# data migration to get the role (and, if wanted, to make it one of their default roles).
ROLES: dict[str, Role] = {
    r.key: r
    for r in [
        Role(
            "rescue.committee",
            Sport.RESCUE,
            "Rescue committee",  # not translated
            _(
                "Runs rescue: leagues, schedules, maps, documents, cabinet, "
                "results; grants rescue roles."
            ),
            _RESCUE_ALL,
            committee=True,
        ),
        Role(
            "rescue.judge",
            Sport.RESCUE,
            "Rescue judge",  # not translated
            _(
                'Judges the runs they are seated on, on the run\'s judge screen (a "My runs" page '
                "is planned)."
            ),
            frozenset(),
        ),
        Role(
            "rescue.inspector",
            Sport.RESCUE,
            "Robot inspector",  # not translated
            _("Inspects the robots of every rescue league: records checks and takes photos."),
            frozenset({Cap.INSPECTION_RECORD}),
        ),
        Role(
            "rescue.reviewer",
            Sport.RESCUE,
            "Document reviewer",  # not translated
            _("Reviews the team documents assigned to them in every rescue league (My reviews)."),
            frozenset({Cap.DOCS_REVIEW}),
        ),
        Role(
            "rescue.interviewer",
            Sport.RESCUE,
            "Interviewer",  # not translated
            _(
                "Interviews the teams assigned to them in every rescue league and scores them "
                "(My interviews)."
            ),
            frozenset({Cap.INTERVIEW_SCORE}),
        ),
        Role(
            "onstage.committee",
            Sport.ONSTAGE,
            "OnStage committee",  # not translated
            _(
                "Runs OnStage: leagues, documents, cabinet, volunteers, results; grants OnStage roles."
            ),
            _ONSTAGE_ALL,
            committee=True,
        ),
        Role(
            "onstage.judge",
            Sport.ONSTAGE,
            "OnStage judge",  # not translated
            _("Sees the tournament on the dashboard; no OnStage judge pages yet."),
            frozenset(),
        ),
        Role(
            "onstage.reviewer",
            Sport.ONSTAGE,
            "Document reviewer",  # not translated
            _("Reviews the team documents assigned to them in every OnStage league (My reviews)."),
            frozenset({Cap.DOCS_REVIEW}),
        ),
        Role(
            "soccer.committee",
            Sport.SOCCER,
            "Soccer committee",  # not translated
            _(
                "Runs soccer: leagues, fixtures, referees, inspection, module registry; the results "
                "desk (results for every match, how to reach a team); grants soccer roles."
            ),
            _SOCCER_ALL,
            committee=True,
        ),
        Role(
            "soccer.inspector",
            Sport.SOCCER,
            "Robot inspector",  # not translated
            _(
                "Runs the inspection desk: scans robots, records checks and photos, assigns "
                "registered modules."
            ),
            # The inspection desk is its own page; no stage progress needed.
            frozenset({Cap.INSPECTION_RECORD}),
        ),
        Role(
            "soccer.reviewer",
            Sport.SOCCER,
            "Document reviewer",  # not translated
            _(
                "Reviews the team documents (TDP, poster, video, journal) assigned to them in "
                "every soccer league (My reviews)."
            ),
            frozenset({Cap.DOCS_REVIEW}),
        ),
        Role(
            "soccer.interviewer",
            Sport.SOCCER,
            "Interviewer",  # not translated
            _(
                "Interviews the teams assigned to them in every soccer league and scores them "
                "(My interviews)."
            ),
            frozenset({Cap.INTERVIEW_SCORE}),
        ),
    ]
}

#: Each sport's reviewer role. A grant is mirrored into per-league reviewer rows of that
#: sport's leagues (``documents.models.sync_reviewer_rows``).
REVIEWER_ROLES: dict[str, str] = {
    Sport.RESCUE: "rescue.reviewer",
    Sport.SOCCER: "soccer.reviewer",
    Sport.ONSTAGE: "onstage.reviewer",
}
REVIEWER_ROLE_KEYS = frozenset(REVIEWER_ROLES.values())
REVIEWER_CAPS = frozenset({Cap.DOCS_REVIEW})  # what a reviewer row grants in its league


def interviewer_role(sport: str) -> str:
    """The sport's interviewer role (soccer and rescue have one): who "Assign" spreads, who the
    "no interviewers" to-do counts, who lands on My interviews."""
    return f"{sport}.interviewer"


#: The roles that only score interviews (``soccer.interviewer``, ``rescue.interviewer``).
INTERVIEWER_ROLE_KEYS = frozenset(interviewer_role(s) for s in (Sport.SOCCER, Sport.RESCUE))
