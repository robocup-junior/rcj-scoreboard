from soccer.catigoal.params import ExistingSnapshot, ImportParams


def test_import_params_defaults():
    p = ImportParams(region_slug="europe")
    assert p.points_win == 3 and p.points_draw == 1 and p.points_loss == 0
    assert p.is_public is False
    assert p.replace_imported is False
    assert p.timezone is None and p.default_country == ""


def test_empty_snapshot_lookups_return_none():
    snap = ExistingSnapshot.empty()
    assert snap.tournament is None
    assert snap.team_pk_by_cid == {}
    assert snap.match_lastpub_by_seq == {}
