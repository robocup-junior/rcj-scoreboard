"""Dataclasses describing the intended import graph, classified per row."""

from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum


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
    n_groups: int = 1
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
class PlannedVenue:
    action: Action
    name: str
    short_name: str


@dataclass
class PlannedStageEntry:
    stage_key: tuple
    catigoal_team_id: int
    group: int | None = None  # round-robin group (from the team's matches), else None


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
    venue_name: str | None = None
    stage_round_index: int | None = None
    group: int | None = None
    code: str = ""
    already_scored: bool = False
    # Ordered (first_name, last_name) tuples from the feed; first = head ref.
    referees: tuple = ()


@dataclass
class PlannedReferee:
    action: Action
    first_name: str
    last_name: str


@dataclass
class ImportWarning:
    kind: str
    message: str


@dataclass
class Plan:
    tournament: PlannedTournament | None = None
    tournament_start_date: object = None
    tournament_end_date: object = None
    leagues: list = field(default_factory=list)
    stages: list = field(default_factory=list)
    teams: list = field(default_factory=list)
    venues: list = field(default_factory=list)
    stage_entries: list = field(default_factory=list)
    matches: list = field(default_factory=list)
    referees: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    def summary(self):
        out = {}
        for attr in ("leagues", "stages", "teams", "venues", "matches", "referees"):
            c = Counter(row.action.value for row in getattr(self, attr))
            out[attr] = {"create": c["create"], "update": c["update"], "skip": c["skip"]}
        out["stage_entries"] = len(self.stage_entries)
        out["warnings"] = len(self.warnings)
        return out
