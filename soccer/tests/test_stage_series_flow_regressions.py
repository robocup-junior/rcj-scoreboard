"""Stage-series configuration must survive the normal entry/advance flows."""

import pytest

from core.models import StageEntry
from core.setup import wizard
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory
from soccer.fixtures import generate_fixtures
from soccer.services import advance, auto_seed, stage_source
from soccer.stages import series
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory, report_match

pytestmark = pytest.mark.django_db


@pytest.fixture
def league(tournament):
    wizard.enable(tournament)
    return LeagueFactory(tournament=tournament, abbrev="FLOW", league_type="soccer")


def teams(league, count=8):
    return [TeamFactory(league=league, name=f"Flow {i}", seed=i) for i in range(1, count + 1)]


def finish_by_seed(stage):
    for match in stage.matches.select_related("home_team", "away_team"):
        report_match(match, *((1, 0) if match.home_team.seed < match.away_team.seed else (0, 1)))


@pytest.mark.parametrize("left_out", [False, True])
def test_existing_consolation_keeps_its_source_and_full_place_range(league, left_out):
    source = StageFactory(league=league, order=1)
    SoccerStageConfigFactory(stage=source, rr_legs=1)
    main = StageFactory(league=league, order=2, stage_type="single_elim")
    SoccerStageConfigFactory(
        stage=main, se_bracket_size=4, seed_source_stage=source, takes_to_place=4
    )
    consolation = StageFactory(league=league, order=3, stage_type="single_elim")
    config = SoccerStageConfigFactory(
        stage=consolation,
        se_bracket_size=4,
        seed_source_stage=source,
        takes_from_place=5,
        takes_to_place=8,
        takes_left_out=left_out,
    )
    # The normal form parser clears best-N knockout counts (its size determines N).
    posted = {
        f"s.FLOW.{i}.{key}": str(value if value is not None else "")
        for i, row in enumerate(series.rows_for(league))
        for key, value in {
            "name": row.name,
            "kind": row.kind,
            "id": row.stage_id,
            "size": row.size,
            "intake": row.intake,
            "n": row.n,
        }.items()
    }
    result = series.apply_series(league, series.parse_rows(posted, "FLOW"), with_teams=False)
    config.refresh_from_db()
    assert (
        config.seed_source_stage_id,
        config.takes_from_place,
        config.takes_to_place,
        config.takes_left_out,
    ) == (source.pk, 5, 8, left_out)
    assert not result.created


@pytest.mark.parametrize("kind", [series.GROUPS, series.ROUND_ROBIN])
def test_advancing_to_groups_deals_receiving_entries_before_generating_fixtures(league, kind):
    teams(league)
    series.apply_series(
        league,
        [
            series.Row(name="Opening", kind=series.ROUND_ROBIN),
            series.Row(name="Receiving", kind=kind, groups=2, n=8),
        ],
    )
    source, target = league.stages.order_by("order")
    finish_by_seed(source)
    result = auto_seed.auto_seed_from_source(target)
    actual = list(target.entries.order_by("seed").values_list("team__seed", "group"))
    expected = (
        series.snake_groups(list(range(1, 9)), 2)
        if kind == series.GROUPS
        else [(i, None) for i in range(1, 9)]
    )
    assert actual == expected
    assert len(result.entries) == 8
    generate_fixtures(target)
    assert target.matches.count() == (12 if kind == series.GROUPS else 28)
    assert set(target.matches.values_list("group", flat=True)) == (
        {1, 2} if kind == series.GROUPS else {None}
    )


@pytest.mark.parametrize(
    ("kind", "intake", "tiered"),
    [
        # S04: a knockout takes a group phase tier by tier, whatever an older save stored.
        (series.KNOCKOUT, series.BEST_N, True),
        (series.KNOCKOUT, series.GROUP_TOP, True),
        (series.KNOCKOUT, None, True),
        # Any other receiving stage still follows its intake.
        (series.ROUND_ROBIN, series.BEST_N, False),
        (series.ROUND_ROBIN, series.GROUP_TOP, True),
    ],
)
def test_group_source_preview_seeding_and_order_follow_receiving_intake(
    league, kind, intake, tiered
):
    teams(league)
    if kind == series.KNOCKOUT:
        receiving = series.Row(name="Final", kind=kind, size="2")
    else:
        receiving = series.Row(
            name="Final", kind=kind, intake=intake, n=2 if intake == series.BEST_N else 1
        )
    series.apply_series(
        league, [series.Row(name="Groups", kind=series.GROUPS, groups=2), receiving]
    )
    source, target = league.stages.order_by("order")
    if kind == series.KNOCKOUT:
        # Saves before S04 stored a knockout's intake; the series no longer writes one.
        meta = wizard.series_meta(league.tournament)
        assert "intake" not in meta[str(target.pk)]
        if intake:
            meta[str(target.pk)] = {"intake": intake, "k": 1}
            wizard.save_series_meta(league.tournament, meta)
    firsts = list(source.entries.filter(group=1).order_by("seed").values_list("team_id", flat=True))
    seconds = list(
        source.entries.filter(group=2).order_by("seed").values_list("team_id", flat=True)
    )
    for match in source.matches.select_related("home_team", "away_team"):
        if match.group == 1:
            score = (1, 0) if match.home_team.seed < match.away_team.seed else (0, 1)
        elif {match.home_team_id, match.away_team_id} == set(seconds[:2]):
            score = (1, 0) if match.home_team_id == seconds[0] else (0, 1)
        else:
            score = (0, 0)
        report_match(match, *score)
    # Group1 winner9/runner-up6; group2 winner5. Overall and tier by tier must differ.
    expected = [firsts[0], seconds[0]] if tiered else firsts[:2]
    plan = auto_seed.selection_plan(target)
    assert [row.team.pk for row in plan.suggested] == expected
    assert stage_source.expected_team_ids(target)[0] == set(expected)
    result = auto_seed.auto_seed_from_source(target)
    assert [entry.team_id for entry in result.entries] == expected
    assert advance.ranked_order(target, list(reversed(result.entries))) == expected
    assert not stage_source.source_status(target).notice


def test_first_knockout_enters_teams_despite_fresh_placeholder_matches(league):
    roster = teams(league, 4)
    result = series.apply_series(
        league, [series.Row(name="Only final", kind=series.KNOCKOUT, size="4")]
    )
    stage = league.stages.get()
    assert stage.matches.exists()
    assert result.entered == 4
    assert list(stage.entries.order_by("seed").values_list("team_id", flat=True)) == [
        t.pk for t in roster
    ]
    generate_fixtures(stage)
    assert stage.matches.filter(home_team__isnull=False).exists()


def test_first_knockout_does_not_enter_over_a_populated_fixture(league):
    roster = teams(league, 4)
    stage = StageFactory(league=league, stage_type="single_elim")
    SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
    existing = MatchFactory(stage=stage, home_team=roster[0], away_team=roster[1])
    before = list(stage.matches.values("pk", "home_team_id", "away_team_id", "status"))
    result = series.apply_series(league, series.rows_for(league))
    assert result.entered == 0 and not StageEntry.objects.filter(stage=stage).exists()
    assert list(stage.matches.values("pk", "home_team_id", "away_team_id", "status")) == before
    assert stage.matches.get().pk == existing.pk
