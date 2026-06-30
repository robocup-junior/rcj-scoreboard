"""End-to-end: parse fixture -> plan -> commit, asserting the headline graph
counts from the validated simulation."""

import pytest

from core.models import League, Stage, Team, Tournament
from core.tests.factories import RegionFactory, UserFactory
from soccer.catigoal.client import RawFeed
from soccer.catigoal.committer import commit_plan
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.params import ExistingSnapshot, ImportParams
from soccer.catigoal.planner import build_plan
from soccer.models import Match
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
@pytest.mark.parametrize(
    "slug, leagues, stages, teams, matches",
    [
        ("RCJI25", 4, 10, 54, 188),
        ("RCJE26", 4, 12, 37, 140),
        ("RCJE2025", 8, 9, 47, 146),
    ],
)
def test_e2e_graph_counts(slug, leagues, stages, teams, matches):
    RegionFactory(slug="europe")
    actor = UserFactory()
    feed = _feed(slug)
    params = ImportParams(region_slug="europe", slug=slug, default_country="BR")
    plan = build_plan(feed, params, ExistingSnapshot.empty())
    commit_plan(plan, params, actor=actor)

    t = Tournament.objects.get(slug=slug.lower())
    assert League.objects.filter(tournament=t).count() == leagues
    assert Stage.objects.filter(league__tournament=t).count() == stages
    assert Team.objects.filter(league__tournament=t).count() == teams
    assert Match.objects.filter(stage__league__tournament=t).count() == matches
    assert not Match.objects.filter(code="").exists()
