"""Host-supplied parameters (absent from the feed) and a read-only snapshot
of existing rows used for create/update/skip classification."""

import datetime
from dataclasses import dataclass, field


@dataclass
class ImportParams:
    region_slug: str  # required: feed has no region
    slug: str = ""  # original CatiGoal slug (upper-case), for external_ref
    timezone: str | None = None  # override; required if feed omits it
    start_date: datetime.date | None = None  # default: min match start date
    end_date: datetime.date | None = None  # default: max match start date
    default_country: str = ""  # ISO-2 for unresolved affiliations
    points_win: int = 3
    points_draw: int = 1
    points_loss: int = 0
    is_public: bool = False
    replace_imported: bool = False
    # When True, both-team matches that already carry goals on CatiGoal are
    # imported as *completed* results (goals from the feed, points recomputed
    # from the scheme above) instead of empty scheduled fixtures. Default off:
    # this app normally owns results once a tournament is loaded (design §5).
    import_scores: bool = False


@dataclass
class ExistingSnapshot:
    """Read-only maps of already-present rows for the tournament slug."""

    tournament: object = None  # core.Tournament or None
    league_pk_by_abbrev: dict = field(default_factory=dict)
    stage_pk_by_key: dict = field(default_factory=dict)  # (abbrev, name) -> pk
    team_pk_by_cid: dict = field(default_factory=dict)  # catigoal id -> pk
    venue_pk_by_name: dict = field(default_factory=dict)
    match_lastpub_by_seq: dict = field(default_factory=dict)  # catigoal number -> last_published
    match_status_by_seq: dict = field(default_factory=dict)  # catigoal number -> local Match.status
    has_non_catigoal_matches: bool = False

    @classmethod
    def empty(cls):
        return cls()
