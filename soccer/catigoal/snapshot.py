"""Load a read-only ExistingSnapshot for a CatiGoal slug, keyed on external_ref."""

from core.models import League, Stage, Team, Tournament, Venue
from soccer.models import Match

from .params import ExistingSnapshot


def load_snapshot(slug):
    # Match on the CatiGoal identity only (stored upper-cased as
    # external_ref.catigoal.slug). A prior import always carries this key, so a
    # bare local-slug fallback would only ever adopt a *foreign* tournament
    # that happens to share the slug — the cross-region merge hazard. The
    # committer refuses an actual slug collision explicitly; here we simply
    # treat "no CatiGoal-keyed row" as a fresh import.
    tournament = Tournament.objects.filter(external_ref__catigoal__slug=slug.upper()).first()
    if tournament is None:
        return ExistingSnapshot.empty()

    snap = ExistingSnapshot(tournament=tournament)
    leagues = list(League.objects.filter(tournament=tournament))
    snap.league_pk_by_abbrev = {lg.abbrev: lg.pk for lg in leagues}

    stages = list(Stage.objects.filter(league__tournament=tournament).select_related("league"))
    snap.stage_pk_by_key = {(s.league.abbrev, s.name): s.pk for s in stages}

    teams = list(Team.objects.filter(league__tournament=tournament))
    for t in teams:
        cid = (t.external_ref or {}).get("catigoal", {}).get("id")
        if cid is not None:
            snap.team_pk_by_cid[cid] = t.pk

    snap.venue_pk_by_name = {v.name: v.pk for v in Venue.objects.filter(tournament=tournament)}

    matches = list(Match.objects.filter(stage__league__tournament=tournament))
    has_foreign = False
    for m in matches:
        ref = (m.external_ref or {}).get("catigoal")
        if ref and "number" in ref:
            snap.match_lastpub_by_seq[ref["number"]] = ref.get("last_published")
            snap.match_status_by_seq[ref["number"]] = m.status
        else:
            has_foreign = True
    snap.has_non_catigoal_matches = has_foreign
    return snap
