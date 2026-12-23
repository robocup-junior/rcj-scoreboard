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


def _league(tournament, abbrev):
    """Another soccer league of the tournament: one league per scenario keeps them apart."""
    return LeagueFactory(tournament=tournament, abbrev=abbrev, league_type="soccer")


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


def test_the_plan_is_done_once_the_last_stage_is_ticked_or_a_grand_final(soccer):
    tournament = soccer.tournament
    # No plan: the item links to the setup Stages step.
    item = _plan_item(soccer)
    assert not item.done
    assert item.url == _series_url(soccer) + f"#series-{soccer.abbrev}"

    # A lone Swiss or round robin waits for the tick.
    for n, stage_type in enumerate((STAGE_TYPE_SWISS, STAGE_TYPE_ROUND_ROBIN)):
        league = _league(tournament, f"L{n}")
        stage = _stage(league, stage_type, 1)
        item = _plan_item(league)
        assert not item.done, stage_type
        assert "This is the last round" in item.hint, stage_type
        _tick(stage, True)
        assert _plan_item(league).done, stage_type

    # A lone group phase is not the last round by default, with teams or remembered before them.
    league = _league(tournament, "GR")
    groups = _stage(league, STAGE_TYPE_ROUND_ROBIN, 1)
    for group in (1, 1, 2, 2):
        StageEntryFactory(stage=groups, group=group)
    item = _plan_item(league)
    assert not item.done
    assert "This is the last round" in item.hint
    league = _league(tournament, "GS")
    groups = _stage(league, STAGE_TYPE_ROUND_ROBIN, 1)
    wizard.save_series_meta(tournament, {str(groups.pk): {"groups": 3}})
    assert not _plan_item(league).done

    # A grand final is the last round by default.
    for n, (knockout_format, size) in enumerate(
        [
            (KNOCKOUT_BRACKET, 2),  # the Final
            (KNOCKOUT_BRACKET, 8),  # a bracket that plays through
            (KNOCKOUT_FINAL_THIRD, 4),
            (KNOCKOUT_PAGE_PLAYOFF, 4),
        ]
    ):
        league = _league(tournament, f"F{n}")
        _stage(league, STAGE_TYPE_SWISS, 1)
        _stage(
            league, STAGE_TYPE_SINGLE_ELIM, 2, se_bracket_size=size, knockout_format=knockout_format
        )
        assert _plan_item(league).done, (knockout_format, size)

    # Any other plan waits for the tick.
    for n, last in enumerate([STAGE_TYPE_SWISS, STAGE_TYPE_ROUND_ROBIN, "semis"]):
        league = _league(tournament, f"W{n}")
        _stage(league, STAGE_TYPE_SWISS, 1)
        if last == "semis":
            stage = _stage(league, STAGE_TYPE_SINGLE_ELIM, 2, **SEMIS)
        else:
            stage = _stage(league, last, 2)
        assert not _plan_item(league).done, last
        _tick(stage, True)
        assert _plan_item(league).done, last

    # An unticked box keeps the plan open; a tick on a stage that is no longer last does not count.
    league = _league(tournament, "UN")
    _tick(_stage(league, STAGE_TYPE_SWISS, 1), False)
    assert not _plan_item(league).done
    league = _league(tournament, "NL")
    _tick(_stage(league, STAGE_TYPE_SWISS, 1), True)
    _stage(league, STAGE_TYPE_SINGLE_ELIM, 2, **SEMIS)
    assert not _plan_item(league).done

    # Whoever configures the league can act on it.
    committee = StaffSnapshot(grants=frozenset({"soccer.committee"}))
    item = _plan_item(soccer, staff=committee)
    assert item.actionable_by(committee)
    assert next_step([item], committee) == item
    rescue = StaffSnapshot(grants=frozenset({"rescue.committee"}))
    assert not _plan_item(soccer, staff=rescue).actionable_by(rescue)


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
    url = _plan_item(empty).url
    response = host_client.get(url.split("#")[0])
    assert response.status_code == 200
    assert 'id="series-EM"' in response.content.decode()

    # Saving stores the tick and completes the plan.
    saving = _league(tournament, "SV")
    semis = {"size": "round:4", "last_seen": "1"}
    _post(host_client, saving, [("Swiss", "swiss", {}), ("Semis", "knockout", semis)])
    assert not _plan_item(saving).done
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
