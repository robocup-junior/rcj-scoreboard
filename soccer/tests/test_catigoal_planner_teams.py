from soccer.catigoal.client import RawFeed
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.params import ImportParams
from soccer.catigoal.planner import plan_teams
from soccer.tests.catigoal_fixtures import load_payload


def _feed(slug):
    return parse_feed(
        RawFeed(
            slug=slug,
            base_url="https://catigoal.com",
            matches_payload=load_payload(slug, "matches"),
            leagues_payload=load_payload(slug, "leagues"),
        )
    )


def test_plan_teams_resolves_country_and_flags_unresolved():
    feed = _feed("RCJI25")
    params = ImportParams(region_slug="x", default_country="BR")
    teams = plan_teams(feed, params)
    by_cid = {t.catigoal_id: t for t in teams}
    assert by_cid[2163].country == "SK"  # LNX Robots - Slovakia
    assert by_cid[2163].country_flagged is False
    composite = [t for t in teams if t.country_flagged]
    assert composite, "expected some flagged (unresolvable) teams"
    assert all(t.country == "BR" for t in composite)  # host default applied
    assert all(t.affiliation_raw is not None for t in teams)


def test_plan_teams_league_abbrev_mapped():
    feed = _feed("RCJE2025")
    teams = plan_teams(feed, ImportParams(region_slug="x"))
    assert all(t.league_abbrev for t in teams)
