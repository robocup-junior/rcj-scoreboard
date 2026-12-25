"""The rows an earlier import left (``ExistingSnapshot``), found by external_ref only."""

from dataclasses import dataclass, field

from core.models import Field, League, Stage, Team, TeamEvent, Tournament
from soccer.models import Match


@dataclass
class ExistingSnapshot:
    tournament: object = None
    league_pk_by_abbrev: dict = field(default_factory=dict)
    stage_pk_by_key: dict = field(default_factory=dict)  # (abbrev, name) -> pk
    team_pk_by_cid: dict = field(default_factory=dict)  # catigoal id -> pk
    field_pk_by_name: dict = field(default_factory=dict)
    # name -> abbrevs of the leagues the field lists; empty: shared by every league
    field_leagues_by_name: dict = field(default_factory=dict)
    match_lastpub_by_seq: dict = field(default_factory=dict)  # catigoal number -> last_published
    match_status_by_seq: dict = field(default_factory=dict)  # catigoal number -> Match.status
    event_lastpub_by_number: dict = field(default_factory=dict)  # catigoal number -> last_published
    has_non_catigoal_matches: bool = False


def imported_tournament(slug) -> Tournament | None:
    # No local-slug fallback: it could only adopt a foreign tournament sharing the slug.
    return Tournament.objects.filter(external_ref__catigoal__slug=slug.upper()).first()


def load_snapshot(slug):
    tournament = imported_tournament(slug)
    if tournament is None:
        return ExistingSnapshot()

    snap = ExistingSnapshot(tournament=tournament)
    snap.league_pk_by_abbrev = {
        lg.abbrev: lg.pk for lg in League.objects.filter(tournament=tournament)
    }
    snap.stage_pk_by_key = {
        (s.league.abbrev, s.name): s.pk
        for s in Stage.objects.filter(league__tournament=tournament).select_related("league")
    }
    for t in Team.objects.filter(league__tournament=tournament):
        cid = (t.external_ref or {}).get("catigoal", {}).get("id")
        if cid is not None:
            snap.team_pk_by_cid[cid] = t.pk
    fields = Field.objects.filter(tournament=tournament, group=Field.Group.SOCCER).prefetch_related(
        "leagues"
    )
    snap.field_pk_by_name = {v.name: v.pk for v in fields}
    snap.field_leagues_by_name = {v.name: {lg.abbrev for lg in v.leagues.all()} for v in fields}

    for m in Match.objects.filter(stage__league__tournament=tournament):
        ref = (m.external_ref or {}).get("catigoal")
        if ref and "number" in ref:
            snap.match_lastpub_by_seq[ref["number"]] = ref.get("last_published")
            snap.match_status_by_seq[ref["number"]] = m.status
        else:
            snap.has_non_catigoal_matches = True
    for ref in TeamEvent.objects.filter(tournament=tournament).values_list(
        "external_ref", flat=True
    ):
        cat = (ref or {}).get("catigoal")
        if cat and "number" in cat:
            snap.event_lastpub_by_number[cat["number"]] = cat.get("last_published")
    return snap
