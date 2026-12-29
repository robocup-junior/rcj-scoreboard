"""Dataclasses describing the intended import graph, classified per row."""

from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum

from django.utils.translation import gettext as _

# Per-row Plan lists counted by Plan.summary() (and shown as preview table rows).
SUMMARY_ROWS = ("leagues", "stages", "teams", "fields", "matches", "events", "referees")


class Action(StrEnum):
    CREATE = "create"
    UPDATE = "update"
    SKIP = "skip"


@dataclass
class PlannedTournament:
    action: Action
    name: str
    slug: str
    timezone: str
    header_type: str
    source_url: str


@dataclass
class PlannedLeague:
    action: Action
    abbrev: str
    name: str
    order: int


@dataclass
class PlannedStage:
    action: Action
    league_abbrev: str
    name: str
    stage_type: str
    order: int
    swiss_rounds: int | None = None
    rr_legs: int | None = None
    se_bracket_size: int | None = None
    stage_round_indexes: list = field(default_factory=list)
    source_stages: list = field(default_factory=list)

    @property
    def key(self):
        return (self.league_abbrev, self.name)


@dataclass
class PlannedTeam:
    action: Action
    catigoal_id: int
    name: str
    league_abbrev: str
    country: str
    country_flagged: bool
    affiliation_raw: str


@dataclass
class PlannedField:
    action: Action
    name: str
    short_name: str


@dataclass
class PlannedStageEntry:
    stage_key: tuple
    catigoal_team_id: int
    group: int | None = None


@dataclass
class PlannedMatch:
    action: Action
    league_abbrev: str
    stage_key: tuple
    sequence: int
    home_team_cid: int | None
    away_team_cid: int | None
    is_bye: bool
    status: str
    last_published: str
    home_goals: int | None = None
    away_goals: int | None = None
    home_points: int | None = None
    away_points: int | None = None
    scheduled_start: str | None = None
    duration: str | None = None
    field_name: str | None = None
    stage_round_index: int | None = None
    group: int | None = None
    referees: tuple = ()  # ordered (first_name, last_name); first = main official


@dataclass
class PlannedEvent:
    """A non-game entry (an interview slot): becomes a draft ``core.TeamEvent`` (#435)."""

    action: Action
    number: int
    league_abbrev: str | None
    name: str
    starts_at: str
    duration: str | None
    place: str
    last_published: str
    team_cids: tuple = ()


@dataclass
class PlannedReferee:
    action: Action
    first_name: str
    last_name: str


@dataclass
class ImportWarning:
    kind: str
    message: str


FIELD_NOT_USABLE = "field_not_usable"


def field_not_usable_message(sequence, league_abbrev, field_name):
    return _(
        "Match %(number)s (%(league)s) is on field %(field)s, which %(league)s may not use; it is "
        "imported without a field."
    ) % {"number": sequence, "league": league_abbrev, "field": repr(field_name)}


@dataclass
class Plan:
    tournament: PlannedTournament | None = None
    tournament_start_date: object = None
    tournament_end_date: object = None
    leagues: list = field(default_factory=list)
    stages: list = field(default_factory=list)
    teams: list = field(default_factory=list)
    fields: list = field(default_factory=list)
    stage_entries: list = field(default_factory=list)
    matches: list = field(default_factory=list)
    events: list = field(default_factory=list)
    referees: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    def warn(self, kind, message):
        self.warnings.append(ImportWarning(kind=kind, message=message))

    def summary(self):
        out = {}
        for attr in SUMMARY_ROWS:
            c = Counter(row.action.value for row in getattr(self, attr))
            out[attr] = {"create": c["create"], "update": c["update"], "skip": c["skip"]}
        out["stage_entries"] = len(self.stage_entries)
        out["warnings"] = len(self.warnings)
        return out
