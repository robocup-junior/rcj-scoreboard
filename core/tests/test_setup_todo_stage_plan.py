"""A league's stage plan to-do (ST-001) and the empty team lists of a stage (ST-022).

A league with no stage plan, or one that stops before the final, is sent to the setup Stages
step; a stage without teams no longer points at the dropped "Copy all teams" button.
"""

import pytest
from django.urls import reverse

from core.scopes import StaffSnapshot
from core.setup.todo import TodoContext, league_todo, next_step
from core.tests.factories import LeagueFactory, StageFactory
from soccer.models import (
    KNOCKOUT_BRACKET,
    KNOCKOUT_FINAL_THIRD,
    KNOCKOUT_PAGE_PLAYOFF,
    KNOCKOUT_SINGLE_ROUND,
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
)
from soccer.tests.factories import SoccerStageConfigFactory

pytestmark = pytest.mark.django_db

HOST = StaffSnapshot(everything=True)


@pytest.fixture
def soccer(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SO", name="Soccer", league_type="soccer")


def _plan_item(league, staff=HOST):
    ctx = TodoContext.load(league.tournament, staff=staff, leagues=[league])
    (item,) = [i for i in league_todo(league, ctx=ctx) if i.step == "plan"]
    return item


def _stage(league, stage_type, order, **config):
    stage = StageFactory(league=league, stage_type=stage_type, order=order)
    SoccerStageConfigFactory(stage=stage, **config)
    return stage


def _series_url(league):
    return (
        reverse("tournament:stage_series", kwargs={"slug": league.tournament.slug})
        + f"#series-{league.abbrev}"
    )


def test_no_plan_links_to_the_setup_stages_step(soccer):
    item = _plan_item(soccer)
    assert not item.done
    assert item.url == _series_url(soccer)


def test_a_plan_that_stops_before_the_final_stays_open_and_links_to_setup(soccer):
    _stage(soccer, STAGE_TYPE_SWISS, 1)
    item = _plan_item(soccer)
    assert not item.done
    assert item.url == _series_url(soccer)
    assert "final" in item.hint
    # Semi-finals only is still short of the final.
    _stage(
        soccer,
        STAGE_TYPE_SINGLE_ELIM,
        2,
        se_bracket_size=4,
        knockout_format=KNOCKOUT_SINGLE_ROUND,
        third_place_match=False,
    )
    assert not _plan_item(soccer).done


def test_a_round_robin_alone_is_not_a_complete_plan(soccer):
    _stage(soccer, STAGE_TYPE_ROUND_ROBIN, 1)
    assert not _plan_item(soccer).done


@pytest.mark.parametrize(
    ("knockout_format", "size"),
    [
        (KNOCKOUT_BRACKET, 2),  # the Final
        (KNOCKOUT_BRACKET, 8),  # a bracket that plays through
        (KNOCKOUT_FINAL_THIRD, 4),
        (KNOCKOUT_PAGE_PLAYOFF, 4),
    ],
)
def test_a_plan_that_ends_in_the_final_is_done(soccer, knockout_format, size):
    _stage(soccer, STAGE_TYPE_SWISS, 1)
    _stage(soccer, STAGE_TYPE_SINGLE_ELIM, 2, se_bracket_size=size, knockout_format=knockout_format)
    assert _plan_item(soccer).done


def test_only_a_host_can_act_on_it_since_the_stages_step_is_theirs(soccer):
    committee = StaffSnapshot(grants=frozenset({"soccer.committee"}))
    item = _plan_item(soccer, staff=committee)
    assert not item.actionable_by(committee)
    assert next_step([item], committee) is None
    assert next_step([item], HOST) == item


def test_the_link_opens_the_stages_step_for_a_host(host_client, soccer):
    _stage(soccer, STAGE_TYPE_SWISS, 1)
    url = _plan_item(soccer).url
    response = host_client.get(url.split("#")[0])
    assert response.status_code == 200
    assert 'id="series-SO"' in response.content.decode()


def test_empty_team_lists_do_not_mention_copy_all_teams(host_client, soccer):
    stage = _stage(soccer, STAGE_TYPE_ROUND_ROBIN, 1)
    url = reverse(
        "tournament:entry_list",
        kwargs={"slug": soccer.tournament.slug, "abbrev": soccer.abbrev, "pk": stage.pk},
    )
    html = host_client.get(url).content.decode()
    # Both empty states are on the page: the fixtures page's and the teams panel's.
    assert "No teams in this stage yet." in html
    assert "No teams yet." in html
    assert "Copy all teams" not in html
