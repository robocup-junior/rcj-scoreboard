"""What an import is asked for (``ImportParams``) and what it would write (``Plan``), classified
per row."""

import datetime
from collections import Counter
from dataclasses import dataclass, field
from enum import StrEnum

from core.models import Tournament

# Per-row Plan lists counted by Plan.summary() (and shown as preview table rows).
SUMMARY_ROWS = ("leagues", "stages", "teams", "fields", "matches", "events", "referees")


@dataclass
class ImportParams:
    region_slug: str
    timezone: str | None = None  # override; required if the feed omits one
    # ISO-2 for unresolved affiliations; "" leaves them without a country, None refuses them.
    default_country: str | None = None
    points_win: int = 3
    points_draw: int = 1
    points_loss: int = 0
    is_public: bool = False
    replace_imported: bool = False
    import_scores: bool = False  # goals become completed results (points recomputed)


class Action(StrEnum):
    CREATE = "create"
    UPDATE = "update"
    SKIP = "skip"


@dataclass
class PlannedTournament:
    row: Tournament | None  # the import of the same CatiGoal tournament, when there is one
    name: str
    slug: str  # lower case; CatiGoal's own code is the same in upper case
    timezone: str

    @property
    def action(self) -> Action:
        return Action.CREATE if self.row is None else Action.UPDATE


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
    scheduled_start: datetime.datetime | None = None
    duration: datetime.timedelta | None = None
    field_name: str | None = None
    stage_round_index: int | None = None
    group: int | None = None
    round_label: str = ""  # "F" or "3RD" where the feed says which place the match decides
    referees: tuple = ()  # ordered (first_name, last_name); first = main official


@dataclass
class PlannedEvent:
    """A non-game entry (an interview slot): becomes a draft ``core.TeamEvent``."""

    action: Action
    number: int
    league_abbrev: str | None
    name: str
    starts_at: datetime.datetime
    duration: datetime.timedelta | None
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


@dataclass
class Plan:
    tournament: PlannedTournament | None = None
    tournament_start_date: datetime.date | None = None
    tournament_end_date: datetime.date | None = None
    has_local_matches: bool = False  # the tournament has matches that are not CatiGoal's
    leagues: list = field(default_factory=list)
    stages: list = field(default_factory=list)
    teams: list = field(default_factory=list)
    fields: list = field(default_factory=list)
    stage_entries: list = field(default_factory=list)
    matches: list = field(default_factory=list)
    events: list = field(default_factory=list)
    referees: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    # ``(parameter, message)`` of what the host must still choose: the import refuses until then.
    blockers: list = field(default_factory=list)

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
