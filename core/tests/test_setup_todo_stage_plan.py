"""A league's stage plan to-do (ST-001, F04) and the empty team lists of a stage (ST-022).

The plan is complete once the league's last stage has the tick "This is the last round" on the
setup Stages step. It starts ticked only for a grand final (P05a); a lone Swiss, round robin or
group phase waits for the host, and saving a plan without the tick warns. A stage without teams
no longer points at the dropped "Copy all teams" button.
"""

import dataclasses

import pytest
from django.urls import reverse

from core.scopes import StaffSnapshot
from core.setup import wizard
from core.setup.todo import TodoContext, league_todo, next_step
from core.tests.factories import LeagueFactory, StageEntryFactory, StageFactory, TeamFactory
from soccer.models import (
    KNOCKOUT_BRACKET,
    KNOCKOUT_FINAL_THIRD,
    KNOCKOUT_PAGE_PLAYOFF,
    KNOCKOUT_SINGLE_ROUND,
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
)
from soccer.stages import series
from soccer.tests.factories import SoccerStageConfigFactory

pytestmark = pytest.mark.django_db

HOST = StaffSnapshot(everything=True)
SEMIS = {"se_bracket_size": 4, "knockout_format": KNOCKOUT_SINGLE_ROUND, "third_place_match": False}


@pytest.fixture
def soccer(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SO", name="Soccer", league_type="soccer")


def _plan_item(league, staff=HOST):
    league.tournament.refresh_from_db()
    ctx = TodoContext.load(league.tournament, staff=staff, leagues=[league])
    (item,) = [i for i in league_todo(league, ctx=ctx) if i.step == "plan"]
    return item


def _stage(league, stage_type, order, **config):
    stage = StageFactory(league=league, stage_type=stage_type, order=order)
    SoccerStageConfigFactory(stage=stage, **config)
    return stage


def _tick(stage, value):
    meta = dict(wizard.series_meta(stage.league.tournament))
    meta[str(stage.pk)] = {**meta.get(str(stage.pk), {}), series.LAST: value}
    wizard.save_series_meta(stage.league.tournament, meta)


def _series_url(league):
    return reverse("tournament:stage_series", kwargs={"slug": league.tournament.slug})


def test_no_plan_links_to_the_setup_stages_step(soccer):
    item = _plan_item(soccer)
    assert not item.done
    assert item.url == _series_url(soccer) + f"#series-{soccer.abbrev}"


@pytest.mark.parametrize("stage_type", [STAGE_TYPE_SWISS, STAGE_TYPE_ROUND_ROBIN])
def test_a_lone_swiss_or_round_robin_waits_for_the_tick(soccer, stage_type):
    stage = _stage(soccer, stage_type, 1)
    item = _plan_item(soccer)
    assert not item.done
    assert "This is the last round" in item.hint
    _tick(stage, True)
    assert _plan_item(soccer).done


def test_a_lone_group_phase_is_not_the_last_round_by_default(soccer):
    groups = _stage(soccer, STAGE_TYPE_ROUND_ROBIN, 1)
    for group in (1, 1, 2, 2):
        StageEntryFactory(stage=groups, group=group)
    item = _plan_item(soccer)
    assert not item.done
    assert "This is the last round" in item.hint


def test_a_group_phase_remembered_before_teams_exist_is_not_the_last_round(soccer):
    groups = _stage(soccer, STAGE_TYPE_ROUND_ROBIN, 1)
    wizard.save_series_meta(soccer.tournament, {str(groups.pk): {"groups": 3}})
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
def test_a_grand_final_is_the_last_round_by_default(soccer, knockout_format, size):
    _stage(soccer, STAGE_TYPE_SWISS, 1)
    _stage(soccer, STAGE_TYPE_SINGLE_ELIM, 2, se_bracket_size=size, knockout_format=knockout_format)
    assert _plan_item(soccer).done


@pytest.mark.parametrize("last", [STAGE_TYPE_SWISS, STAGE_TYPE_ROUND_ROBIN, "semis"])
def test_other_plans_wait_for_the_tick(soccer, last):
    _stage(soccer, STAGE_TYPE_SWISS, 1)
    if last == "semis":
        stage = _stage(soccer, STAGE_TYPE_SINGLE_ELIM, 2, **SEMIS)
    else:
        stage = _stage(soccer, last, 2)
    assert not _plan_item(soccer).done
    _tick(stage, True)
    assert _plan_item(soccer).done


def test_an_unticked_box_keeps_the_plan_open(soccer):
    _tick(_stage(soccer, STAGE_TYPE_SWISS, 1), False)
    assert not _plan_item(soccer).done


def test_a_tick_on_a_stage_that_is_no_longer_last_does_not_count(soccer):
    _tick(_stage(soccer, STAGE_TYPE_SWISS, 1), True)
    _stage(soccer, STAGE_TYPE_SINGLE_ELIM, 2, **SEMIS)
    assert not _plan_item(soccer).done


def test_whoever_configures_the_league_can_act_on_it(soccer):
    committee = StaffSnapshot(grants=frozenset({"soccer.committee"}))
    item = _plan_item(soccer, staff=committee)
    assert item.actionable_by(committee)
    assert next_step([item], committee) == item
    rescue = StaffSnapshot(grants=frozenset({"rescue.committee"}))
    assert not _plan_item(soccer, staff=rescue).actionable_by(rescue)


# -- the tick on the Stages page --------------------------------------------------------------


def _last_box(html, abbrev, index):
    return f'id="s.{abbrev}.{index}.last" name="s.{abbrev}.{index}.last" value="1"'


def test_the_page_shows_the_tick_on_the_last_stage_only(host_client, soccer):
    series.apply_series(
        soccer,
        [
            series.Row(name="Swiss", kind=series.SWISS, rounds=3),
            series.Row(name="Semis", kind=series.KNOCKOUT, size="round:4"),
        ],
    )
    html = host_client.get(_series_url(soccer)).content.decode()
    assert "s.SO.0.last" not in html
    assert 'name="s.SO.1.last_seen" value="1"' in html
    # Saved unticked (Semi-finals is not a grand final), so the box is not checked.
    assert _last_box(html, "SO", 1) + ">" in html


def test_the_page_leaves_a_lone_swiss_and_a_lone_group_phase_unticked(host_client, soccer):
    html = host_client.get(_series_url(soccer)).content.decode()
    # The empty league's first row is a Swiss, not saved yet: unticked, following the default.
    assert _last_box(html, "SO", 0) + " data-auto>" in html
    series.apply_series(soccer, [series.Row(name="Groups", kind=series.GROUPS, groups=2)])
    html = host_client.get(_series_url(soccer)).content.decode()
    assert _last_box(html, "SO", 0) + ">" in html


def _post(client, league, rows, follow=False, **extra):
    data = {"save_league": league.abbrev, **extra}
    for i, (name, kind, more) in enumerate(rows):
        data[f"s.{league.abbrev}.{i}.name"] = name
        data[f"s.{league.abbrev}.{i}.kind"] = kind
        data.update({f"s.{league.abbrev}.{i}.{k}": v for k, v in more.items()})
    return client.post(_series_url(league), data, follow=follow)


def test_saving_the_page_stores_the_tick_and_completes_the_plan(host_client, soccer):
    semis = {"size": "round:4", "last_seen": "1"}
    _post(host_client, soccer, [("Swiss", "swiss", {}), ("Semis", "knockout", semis)])
    assert not _plan_item(soccer).done
    stages = list(soccer.stages.order_by("order"))
    ids = [{"id": str(s.pk)} for s in stages]
    _post(
        host_client,
        soccer,
        [("Swiss", "swiss", ids[0]), ("Semis", "knockout", {**ids[1], **semis, "last": "1"})],
    )
    assert _plan_item(soccer).done
    assert wizard.series_meta(soccer.tournament)[str(stages[1].pk)][series.LAST] is True


def test_saving_a_lone_swiss_unticked_keeps_the_plan_open_and_warns(host_client, soccer):
    response = _post(host_client, soccer, [("Swiss", "swiss", {"last_seen": "1"})], follow=True)
    assert not _plan_item(soccer).done
    assert "SO: no stage is ticked" in response.content.decode()


def test_saving_a_ticked_plan_does_not_warn(host_client, soccer):
    ticked = {"last_seen": "1", "last": "1"}
    response = _post(host_client, soccer, [("Swiss", "swiss", ticked)], follow=True)
    assert _plan_item(soccer).done
    assert "no stage is ticked" not in response.content.decode()


def test_adding_a_stage_moves_the_tick_to_it(soccer):
    series.apply_series(soccer, [series.Row(name="Swiss", kind=series.SWISS, rounds=3, last=True)])
    swiss = soccer.stages.get()
    assert _plan_item(soccer).done
    rows = series.rows_for(soccer)
    series.apply_series(
        soccer, [*rows, series.Row(name="Semis", kind=series.KNOCKOUT, size="round:4")]
    )
    meta = wizard.series_meta(soccer.tournament)
    assert series.LAST not in meta[str(swiss.pk)]
    assert not _plan_item(soccer).done


def test_a_stage_with_fixtures_still_takes_the_tick(soccer):
    for seed in range(1, 5):
        TeamFactory(league=soccer, seed=seed)
    series.apply_series(
        soccer,
        [
            series.Row(name="Swiss", kind=series.SWISS, rounds=2),
            series.Row(name="Semis", kind=series.KNOCKOUT, size="round:4"),
        ],
    )
    rows = series.rows_for(soccer)
    assert rows[0].locked
    result = series.apply_series(soccer, [rows[0], dataclasses.replace(rows[1], last=True)])
    assert _plan_item(soccer).done
    assert not result.notes  # the tick is not an intake change
    # Untick on the stage with fixtures: the plan reopens.
    rows = series.rows_for(soccer)
    rows[1].last = False
    series.apply_series(soccer, rows)
    assert not _plan_item(soccer).done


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
