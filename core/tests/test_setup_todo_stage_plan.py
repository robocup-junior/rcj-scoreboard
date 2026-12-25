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
from core.setup.todo import TodoContext, league_todo
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
)
from soccer.stages import series
from soccer.tests.factories import SoccerStageConfigFactory

pytestmark = pytest.mark.django_db

HOST = StaffSnapshot(everything=True)


@pytest.fixture
def soccer(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SO", name="Soccer", league_type="soccer")


def _league(tournament, abbrev):
    """Another soccer league of the tournament: one league per scenario keeps them apart."""
    return LeagueFactory(tournament=tournament, abbrev=abbrev, league_type="soccer")


def _plan_items(*leagues, staff=HOST):
    """The "plan" to-do of each league, from ONE load of the tournament's to-do context."""
    tournament = leagues[0].tournament
    tournament.refresh_from_db()
    ctx = TodoContext.load(tournament, staff=staff, leagues=list(leagues))
    return [next(i for i in league_todo(league, ctx=ctx) if i.step == "plan") for league in leagues]


def _plan_item(league, staff=HOST):
    return _plan_items(league, staff=staff)[0]


def _stage(league, stage_type, order, **config):
    stage = StageFactory(league=league, stage_type=stage_type, order=order)
    SoccerStageConfigFactory(stage=stage, **config)
    return stage


def _series_url(league):
    return reverse("tournament:stage_series", kwargs={"slug": league.tournament.slug})


def test_adding_a_stage_moves_the_tick_and_a_stage_with_fixtures_still_takes_it(soccer):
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

    league = _league(soccer.tournament, "FX")
    for seed in range(1, 5):
        TeamFactory(league=league, seed=seed)
    series.apply_series(
        league,
        [
            series.Row(name="Swiss", kind=series.SWISS, rounds=2),
            series.Row(name="Semis", kind=series.KNOCKOUT, size="round:4"),
        ],
    )
    rows = series.rows_for(league)
    assert rows[0].locked
    result = series.apply_series(league, [rows[0], dataclasses.replace(rows[1], last=True)])
    assert _plan_item(league).done
    assert not result.notes  # the tick is not an intake change
    # Untick on the stage with fixtures: the plan reopens.
    rows = series.rows_for(league)
    rows[1].last = False
    series.apply_series(league, rows)
    assert not _plan_item(league).done


# -- the tick on the Stages page --------------------------------------------------------------


def _last_box(html, abbrev, index):
    return f'id="s.{abbrev}.{index}.last" name="s.{abbrev}.{index}.last" value="1"'


def _post(client, league, rows, follow=False, **extra):
    data = {"save_league": league.abbrev, **extra}
    for i, (name, kind, more) in enumerate(rows):
        data[f"s.{league.abbrev}.{i}.name"] = name
        data[f"s.{league.abbrev}.{i}.kind"] = kind
        data.update({f"s.{league.abbrev}.{i}.{k}": v for k, v in more.items()})
    return client.post(_series_url(league), data, follow=follow)


@pytest.mark.sweep
def test_the_stages_page_shows_and_saves_the_tick(host_client, soccer):
    tournament = soccer.tournament
    # The tick shows on the last stage only (saved unticked: Semi-finals is not a grand final).
    series.apply_series(
        soccer,
        [
            series.Row(name="Swiss", kind=series.SWISS, rounds=3),
            series.Row(name="Semis", kind=series.KNOCKOUT, size="round:4"),
        ],
    )
    # The empty leagues' first row is a Swiss, not saved yet: unticked, following the default.
    empty = _league(tournament, "EM")
    groups = _league(tournament, "GP")
    series.apply_series(groups, [series.Row(name="Groups", kind=series.GROUPS, groups=2)])
    html = host_client.get(_series_url(soccer)).content.decode()
    assert "s.SO.0.last" not in html
    assert 'name="s.SO.1.last_seen" value="1"' in html
    assert _last_box(html, "SO", 1) + ">" in html
    assert _last_box(html, "EM", 0) + " data-auto>" in html
    assert _last_box(html, "GP", 0) + ">" in html

    # The link opens the Stages step for a host.
    response = host_client.get(_series_url(empty))
    assert response.status_code == 200
    assert 'id="series-EM"' in response.content.decode()

    # Saving stores the tick and completes the plan.
    saving = _league(tournament, "SV")
    semis = {"size": "round:4", "last_seen": "1"}
    _post(host_client, saving, [("Swiss", "swiss", {}), ("Semis", "knockout", semis)])
    stages = list(saving.stages.order_by("order"))
    ids = [{"id": str(s.pk)} for s in stages]
    _post(
        host_client,
        saving,
        [("Swiss", "swiss", ids[0]), ("Semis", "knockout", {**ids[1], **semis, "last": "1"})],
    )
    assert _plan_item(saving).done
    assert wizard.series_meta(tournament)[str(stages[1].pk)][series.LAST] is True

    # A lone Swiss saved unticked keeps the plan open and warns; a ticked plan does not warn.
    lone = _league(tournament, "LN")
    response = _post(host_client, lone, [("Swiss", "swiss", {"last_seen": "1"})], follow=True)
    assert not _plan_item(lone).done
    assert "LN: no stage is ticked" in response.content.decode()
    ticked = _league(tournament, "TK")
    response = _post(
        host_client, ticked, [("Swiss", "swiss", {"last_seen": "1", "last": "1"})], follow=True
    )
    assert _plan_item(ticked).done
    assert "TK: no stage is ticked" not in response.content.decode()

    # An empty stage's team lists do not mention the dropped "Copy all teams" button.
    stage = _stage(empty, STAGE_TYPE_ROUND_ROBIN, 1)
    url = reverse(
        "tournament:entry_list",
        kwargs={"slug": tournament.slug, "abbrev": empty.abbrev, "pk": stage.pk},
    )
    html = host_client.get(url).content.decode()
    # Both empty states are on the page: the fixtures page's and the teams panel's.
    assert "No teams in this stage yet." in html
    assert "No teams yet." in html
    assert "Copy all teams" not in html
