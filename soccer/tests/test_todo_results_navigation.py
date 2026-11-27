"""Follow the provider's results task into the promised league/unscored grid."""

from urllib.parse import parse_qs, urlsplit

import pytest
from django.utils import timezone

from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, league_todo
from core.tests.factories import LeagueFactory, StageFactory
from soccer.tests.factories import MatchFactory, report_match

pytestmark = pytest.mark.django_db


@pytest.fixture
def grid(tournament):
    league = LeagueFactory(tournament=tournament, abbrev="TARGET", league_type="soccer")
    other = LeagueFactory(tournament=tournament, abbrev="OTHER", league_type="soccer")
    stage, other_stage = StageFactory(league=league), StageFactory(league=other)
    pending = MatchFactory(stage=stage, scheduled_start=timezone.now())
    scored = report_match(MatchFactory(stage=stage), 2, 1)
    foreign = MatchFactory(stage=other_stage)
    ctx = TodoContext.load(tournament, staff=StaffSnapshot(everything=True), leagues=[league])
    item = next(row for row in league_todo(league, ctx=ctx) if row.step == "enter_results")
    return league, pending, scored, foreign, item


def test_results_task_url_names_the_league_abbreviation_and_unscored_filter(grid):
    league, _, _, _, item = grid
    assert parse_qs(urlsplit(item.url).query) == {"league": [league.abbrev], "unscored": ["1"]}


def test_following_results_task_excludes_scored_and_other_league_matches(host_client, grid):
    league, pending, scored, foreign, item = grid
    response = host_client.get(item.url)
    assert response.status_code == 200
    assert [row.pk for row in response.context["rows"]] == [pending.pk]
    assert response.context["filter_league"] == league.abbrev
    assert response.context["filter_unscored"]
    html = response.content.decode()
    assert f'data-code="{pending.code}"' in html
    assert f'data-code="{scored.code}"' not in html
    assert f'data-code="{foreign.code}"' not in html
