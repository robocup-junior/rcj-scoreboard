"""Host-supplied import parameters and the read-only snapshot of existing rows."""

import datetime
from dataclasses import dataclass, field


@dataclass
class ImportParams:
    region_slug: str
    slug: str = ""  # original CatiGoal slug (upper-case), for external_ref
    timezone: str | None = None  # override; required if the feed omits one
    start_date: datetime.date | None = None  # default: min/max match start date
    end_date: datetime.date | None = None
    default_country: str = ""  # ISO-2 for unresolved affiliations
    points_win: int = 3
    points_draw: int = 1
    points_loss: int = 0
    is_public: bool = False
    replace_imported: bool = False
    # Import CatiGoal goals as completed results (points recomputed from the
    # scheme above) instead of empty scheduled fixtures.
    import_scores: bool = False


@dataclass
class ExistingSnapshot:
    tournament: object = None
    league_pk_by_abbrev: dict = field(default_factory=dict)
    stage_pk_by_key: dict = field(default_factory=dict)  # (abbrev, name) -> pk
    team_pk_by_cid: dict = field(default_factory=dict)  # catigoal id -> pk
    venue_pk_by_name: dict = field(default_factory=dict)
    match_lastpub_by_seq: dict = field(default_factory=dict)  # catigoal number -> last_published
    match_status_by_seq: dict = field(default_factory=dict)  # catigoal number -> Match.status
    has_non_catigoal_matches: bool = False

    @classmethod
    def empty(cls):
        return cls()
