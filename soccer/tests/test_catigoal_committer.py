import pytest

from core.models import League, Stage, Team, Tournament
from core.tests.factories import RegionFactory, UserFactory
from soccer.catigoal.client import RawFeed
from soccer.catigoal.committer import commit_plan
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.params import ExistingSnapshot, ImportParams
from soccer.catigoal.planner import build_plan
from soccer.catigoal.snapshot import load_snapshot
from soccer.models import Match, Referee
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


@pytest.mark.django_db
def test_commit_creates_full_graph_rcje26():
    RegionFactory(slug="europe")
    actor = UserFactory()
    feed = _feed("RCJE26")
    params = ImportParams(region_slug="europe", slug="RCJE26")
    plan = build_plan(feed, params, ExistingSnapshot.empty())

    result = commit_plan(plan, params, actor=actor)

    t = Tournament.objects.get(slug="rcje26")
    assert t.external_ref["catigoal"]["slug"] == "RCJE26"
    assert League.objects.filter(tournament=t).count() == 4
    assert Stage.objects.filter(league__tournament=t).count() == 12
    assert Team.objects.filter(league__tournament=t).count() == 37
    assert Match.objects.filter(stage__league__tournament=t).count() == 140
    assert Referee.objects.filter(tournament=t).count() == 39
    assert result.created["matches"] == 140


@pytest.mark.django_db
def test_commit_bye_is_canonical_and_match_has_code():
    RegionFactory(slug="europe")
    actor = UserFactory()
    feed = _feed("RCJI25")
    params = ImportParams(region_slug="europe", slug="RCJI25", default_country="BR")
    plan = build_plan(feed, params, ExistingSnapshot.empty())

    commit_plan(plan, params, actor=actor)

    byes = Match.objects.filter(is_bye=True)
    assert byes.exists()
    b = byes.first()
    assert b.status == "completed" and b.home_goals == 10 and b.away_goals == 0
    assert b.code  # auto-generated code present
    swiss = Match.objects.filter(stage__stage_type="swiss", is_bye=False).first()
    assert swiss.stage_round is not None


@pytest.mark.django_db
def test_reimport_is_idempotent_noop():
    RegionFactory(slug="europe")
    actor = UserFactory()
    feed = _feed("RCJE26")
    params = ImportParams(region_slug="europe", slug="RCJE26")

    plan1 = build_plan(feed, params, ExistingSnapshot.empty())
    commit_plan(plan1, params, actor=actor)
    n_after_first = Match.objects.count()

    snap = load_snapshot("RCJE26")
    plan2 = build_plan(feed, params, snap)
    result2 = commit_plan(plan2, params, actor=actor)

    assert Match.objects.count() == n_after_first
    assert result2.created["matches"] == 0
    assert result2.skipped["matches"] == 140
