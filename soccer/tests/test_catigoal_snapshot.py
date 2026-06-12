import pytest

from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    TournamentFactory,
)
from soccer.catigoal.snapshot import load_snapshot


@pytest.mark.django_db
def test_load_snapshot_empty_when_no_tournament():
    snap = load_snapshot("nope")
    assert snap.tournament is None
    assert snap.team_pk_by_cid == {}


@pytest.mark.django_db
def test_load_snapshot_finds_existing_catigoal_rows():
    t = TournamentFactory(slug="rcji25", external_ref={"catigoal": {"slug": "RCJI25"}})
    lg = LeagueFactory(tournament=t, abbrev="OPEN")
    team = TeamFactory(league=lg, external_ref={"catigoal": {"id": 2163}})
    snap = load_snapshot("RCJI25")
    assert snap.tournament.pk == t.pk
    assert snap.league_pk_by_abbrev["OPEN"] == lg.pk
    assert snap.team_pk_by_cid[2163] == team.pk
