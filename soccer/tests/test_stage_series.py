"""The stage series of the setup wizard (S13, S28): creating, editing, intake and fixtures."""

from functools import partial

import pytest
from django.utils import timezone

from core.models import StageEntry
from core.setup import wizard
from core.tests.factories import LeagueFactory, StageFactory, TeamFactory, UserFactory
from soccer.fixtures import generate_fixtures
from soccer.models import Match
from soccer.services import advance, auto_seed, stage_source
from soccer.stages import series
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory, report_match
from soccer.tests.stage_series_helpers import _groups, _teams
from tests.facets import run_facets

pytestmark = pytest.mark.django_db


@pytest.fixture
def league(tournament):
    wizard.enable(tournament)
    return LeagueFactory(tournament=tournament, abbrev="SR", name="Soccer Rest")


def _other_league(league, abbrev):
    return LeagueFactory(tournament=league.tournament, abbrev=abbrev, name=f"Soccer {abbrev}")


def _score_groups(stage, win_by):
    """Set every match of ``stage``: the better seed wins by ``win_by(better, worse)`` goals (0: a draw)."""
    reporter = UserFactory()
    for match in Match.objects.filter(stage=stage).select_related("home_team", "away_team"):
        better, worse = sorted((match.home_team.seed, match.away_team.seed))
        goals = win_by(better, worse)
        better_home = match.home_team.seed == better
        match.home_goals, match.away_goals = (goals, 0) if better_home else (0, goals)
        match.home_points = match.away_points = None  # derived again from the new goals
        match.status = Match.Status.COMPLETED
        match.reported_by, match.reported_at = reporter, timezone.now()
        match.save()


def _three_groups():
    return [
        series.Row(name="Groups", kind=series.GROUPS, groups=3),
        series.Row(name="Semi-finals", kind=series.KNOCKOUT, size="4"),
    ]


def facet_a_series_creates_edits_and_refuses_stages_with_their_intake(league):
    """One league per scenario of the series rules; none needs teams, so the whole file of
    structure rules shares one test."""
    # Stages in order, each with its intake; a knockout's bracket is planned ahead.
    rows = [
        series.Row(name="Swiss", kind=series.SWISS, rounds=4),
        series.Row(name="Round robin", kind=series.ROUND_ROBIN, intake=series.BEST_N, n=6),
        series.Row(name="Finals", kind=series.KNOCKOUT, size="4"),
    ]
    result = series.apply_series(league, rows)
    swiss, rr, finals = league.stages.order_by("order")
    assert [s.stage_type for s in (swiss, rr, finals)] == ["swiss", "round_robin", "single_elim"]
    assert swiss.soccer_config.swiss_rounds == 4
    assert rr.soccer_config.seed_source_stage == swiss and rr.soccer_config.takes_to_place == 6
    assert finals.soccer_config.seed_source_stage == rr
    assert finals.soccer_config.takes_to_place == 4, "a knockout takes what it needs"
    assert len(result.created) == 3
    assert finals.matches.exists() and "No teams yet" in " ".join(result.notes)

    # Saving again edits, never duplicates, and never changes an existing stage's type.
    edit = _other_league(league, "ED")
    series.apply_series(edit, [series.Row(name="Swiss", kind=series.SWISS, rounds=3)])
    rows = series.rows_for(edit)
    rows[0].name = "Swiss opening"
    rows.append(series.Row(name="Finals", kind=series.KNOCKOUT, size="2"))
    result = series.apply_series(edit, rows)
    assert result.renamed == 1 and len(result.created) == 1
    again = series.apply_series(edit, series.rows_for(edit))
    assert not again.created and not again.renamed, "saving unchanged rows"
    assert list(edit.stages.order_by("order").values_list("name", flat=True)) == [
        "Swiss opening",
        "Finals",
    ]
    rows = series.rows_for(edit)
    rows[0].kind = series.ROUND_ROBIN
    result = series.apply_series(edit, rows)
    assert edit.stages.get(order=1).stage_type == "swiss"
    assert any("not changed" in n for n in result.notes)

    # A series that does not fit is refused with every problem, and nothing is saved.
    refused = _other_league(league, "RF")
    rows = [
        series.Row(name="Swiss", kind=series.SWISS),
        series.Row(name="RR", kind=series.ROUND_ROBIN, intake=series.GROUP_TOP, n=2),
        series.Row(name="Last", kind=series.ROUND_ROBIN, n=0),
    ]
    with pytest.raises(series.SeriesError) as error:
        series.apply_series(refused, rows)
    assert "group phase just before" in str(error.value)
    assert "best N needs a number of 1 or more" in str(error.value)
    assert not refused.stages.exists()

    # A stale count or "top K" never refuses a knockout: it takes its size (S04).
    stale = _other_league(league, "ST")
    series.apply_series(
        stale,
        [
            series.Row(name="Swiss", kind=series.SWISS),
            series.Row(name="Finals", kind=series.KNOCKOUT, size="8", intake=series.GROUP_TOP, n=3),
        ],
    )
    assert stale.stages.get(name="Finals").soccer_config.takes_to_place == 8
    assert series.rows_for(stale)[1].n is None

    # The group count survives before teams exist.
    series.apply_series(refused, _groups())
    rows = series.rows_for(refused)
    assert rows[0].kind == series.GROUPS and rows[0].groups == 2
    assert rows[1].kind == series.KNOCKOUT


def facet_the_third_place_tick_makes_a_final_and_a_small_final_only_on_a_final(league):
    # The Final with the tick is saved as a final and a small final, and reads back ticked.
    series.apply_series(
        league,
        [
            series.Row(name="Swiss", kind=series.SWISS, rounds=3),
            series.Row(name="Semi-finals", kind=series.KNOCKOUT, size="4", third=False),
            series.Row(name="Final", kind=series.KNOCKOUT, size="2", third=True),
        ],
    )
    semis, final = list(league.stages.order_by("order"))[1:]
    assert final.soccer_config.knockout_format == "final_third"
    assert final.soccer_config.se_bracket_size == 4
    assert final.soccer_config.takes_to_place == 4  # the 2 winners and the 2 losers
    assert semis.soccer_config.third_place_match is False
    back = series.rows_for(league)[-1]
    assert (back.size, series.third_for(back)) == ("2", True)

    # Without the tick the Final takes two teams, and a stored default flag keeps it plain.
    plain = _other_league(league, "PL")
    series.apply_series(plain, [series.Row(name="Swiss", kind=series.SWISS, rounds=3)])
    series.apply_series(
        plain, [*series.rows_for(plain), series.Row(name="F", kind="knockout", size="2")]
    )
    config = plain.stages.order_by("order").last().soccer_config
    assert (config.knockout_format, config.takes_to_place) == ("bracket", 2)
    assert not series.rows_for(plain)[-1].third

    # A semi-finals row stores a single round and never a third place.
    single = _other_league(league, "SG")
    series.apply_series(
        single,
        [
            series.Row(name="Swiss", kind=series.SWISS, rounds=3),
            series.Row(name="Semis", kind=series.KNOCKOUT, size="round:4", third=True),
            series.Row(name="Final", kind=series.KNOCKOUT, size="2", third=True),
        ],
    )
    _swiss, semis, final = single.stages.order_by("order")
    assert (semis.soccer_config.knockout_format, semis.soccer_config.se_bracket_size) == (
        "single_round",
        4,
    )
    assert not semis.soccer_config.third_place_match
    assert semis.soccer_config.takes_to_place == 4
    assert [m.code.rsplit(":", 1)[1] for m in semis.matches.order_by("sequence")] == ["SF1", "SF2"]
    assert (final.soccer_config.knockout_format, final.soccer_config.takes_to_place) == (
        "final_third",
        4,
    )
    rows = series.rows_for(single)
    assert [r.size for r in rows[1:]] == ["round:4", "2"]
    assert not rows[1].third and rows[2].third


def facet_a_series_with_teams_deals_generates_and_enters(league):
    # Too few teams keep the structure and say why.
    _teams(league, 1)
    result = series.apply_series(league, [series.Row(name="RR", kind=series.ROUND_ROBIN)])
    assert league.stages.count() == 1
    assert not result.generated and any("not generated" in n for n in result.notes)
    assert StageEntry.objects.count() == 1

    # A Swiss first stage gets round one when teams exist.
    swiss_league = _other_league(league, "SW")
    _teams(swiss_league, 6)
    result = series.apply_series(swiss_league, [series.Row(name="Swiss", kind=series.SWISS)])
    swiss = swiss_league.stages.get()
    assert result.generated == ["Swiss"]
    assert Match.objects.filter(stage=swiss).count() >= 3  # round 1, and the rounds ahead
    assert swiss.soccer_config.swiss_rounds == series.suggested_rounds(6)

    # A plain stage keeps every team ungrouped and feeds the best of them to the final.
    plain = _other_league(league, "PS")
    teams = _teams(plain, 4)
    series.apply_series(
        plain,
        [
            series.Row(name="RR", kind=series.ROUND_ROBIN),
            series.Row(name="Final", kind=series.KNOCKOUT, size="2"),
        ],
    )
    first, final = plain.stages.order_by("order")
    assert first.entries.count() == len(teams) and not first.entries.filter(group__isnull=False)
    _score_groups(first, lambda better, worse: 1)
    auto_seed.auto_seed_from_source(final)
    assert sorted(final.entries.values_list("team__seed", flat=True)) == [1, 2]

    # The first knockout enters the teams despite its fresh placeholder matches.
    only = _other_league(league, "OF")
    roster = _teams(only, 4)
    result = series.apply_series(
        only, [series.Row(name="Only final", kind=series.KNOCKOUT, size="4")]
    )
    stage = only.stages.get()
    assert stage.matches.exists() and result.entered == 4
    assert list(stage.entries.order_by("seed").values_list("team_id", flat=True)) == [
        t.pk for t in roster
    ]
    generate_fixtures(stage)
    assert stage.matches.filter(home_team__isnull=False).exists()

    # ... but not over a populated fixture.
    populated = _other_league(league, "PF")
    roster = _teams(populated, 4)
    stage = StageFactory(league=populated, stage_type="single_elim")
    SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
    existing = MatchFactory(stage=stage, home_team=roster[0], away_team=roster[1])
    before = list(stage.matches.values("pk", "home_team_id", "away_team_id", "status"))
    result = series.apply_series(populated, series.rows_for(populated))
    assert result.entered == 0 and not StageEntry.objects.filter(stage=stage).exists()
    assert list(stage.matches.values("pk", "home_team_id", "away_team_id", "status")) == before
    assert stage.matches.get().pk == existing.pk


def facet_two_groups_into_a_knockout_deal_rank_and_flag_the_cut(league):
    _teams(league, 8)
    result = series.apply_series(league, _groups())
    groups_stage, finals = league.stages.order_by("order")
    assert groups_stage.stage_type == "round_robin"  # a group phase is round-robin groups
    by_group = {}
    for entry in groups_stage.entries.select_related("team"):
        by_group.setdefault(entry.group, []).append(entry.team.seed)
    # Seeds 1..8 snake over two groups: 1,4,5,8 and 2,3,6,7.
    assert {k: sorted(v) for k, v in by_group.items()} == {1: [1, 4, 5, 8], 2: [2, 3, 6, 7]}
    assert result.entered == 8 and result.generated == ["Groups"]
    assert Match.objects.filter(stage=groups_stage).count() == 12  # 6 per group of 4
    assert set(Match.objects.filter(stage=groups_stage).values_list("group", flat=True)) == {1, 2}
    assert finals.soccer_config.takes_to_place == 4  # its size

    # Saving a knockout again says nothing about its intake, whatever was stored before S04.
    assert finals.matches.exists()  # the planned bracket locks it
    meta = wizard.series_meta(league.tournament)
    meta[str(finals.pk)] = {"intake": series.GROUP_TOP, "k": 2}
    wizard.save_series_meta(league.tournament, meta)
    again = series.apply_series(league, series.rows_for(league))
    assert not any("intake" in note for note in again.notes)

    # A tie at the cut inside a group is flagged like the stage cut: every team of a group is level.
    _score_groups(groups_stage, lambda better, worse: 0)
    plan = auto_seed.selection_plan(finals)
    assert plan.tied_run and plan.snapshot is not None
    assert plan.snapshot.tied_ids == {t.pk for t in plan.tied_run}
    with pytest.raises(auto_seed.AutoSeedTieAtCut):
        auto_seed.auto_seed_from_source(finals)

    # A clean cut is not flagged, and the knockout takes the winners first, then the runners-up.
    _score_groups(groups_stage, lambda better, worse: 1)
    plan = auto_seed.selection_plan(finals)
    assert not plan.tied_run and plan.snapshot is None
    rows = auto_seed.source_ranking(groups_stage)
    assert [row.team.seed for row in rows[:2]] == [1, 2]
    assert sorted(row.team.seed for row in rows[2:4]) == [3, 4]
    auto_seed.auto_seed_from_source(finals)
    taken = sorted(finals.entries.values_list("team__seed", flat=True))
    assert taken == [1, 2, 3, 4]  # not the overall best four by points alone

    # V5-6: a group-less entry used to mean "no filter" and ranked every team again.
    extra = TeamFactory(league=league, name="Late", seed=9)
    StageEntry.objects.create(stage=groups_stage, team=extra, group=None)
    teams = [row.team.pk for row in auto_seed.source_ranking(groups_stage)]
    assert len(teams) == len(set(teams)) == 8


def facet_three_groups_into_a_knockout_of_four_cut_tier_by_tier(league):
    # Groups 1,6,7 / 2,5,8 / 3,4,9: the best runner-up goes on to the knockout of four.
    _teams(league, 9)
    series.apply_series(league, _three_groups())
    groups_stage, semis = league.stages.order_by("order")
    assert semis.soccer_config.takes_to_place == 4

    # Every match won 1-0: the three runners-up are level and only the team id would order them.
    _score_groups(groups_stage, lambda better, worse: 1)
    plan = auto_seed.selection_plan(semis)
    assert [row.team.seed for row in plan.suggested[:3]] == [1, 2, 3], "level runners-up"
    assert sorted(team.seed for team in plan.tied_run) == [4, 5, 6]

    # Group 3,4,9 sends its runner-up, who drew with its third: a tie inside the group too.
    _score_groups(
        groups_stage, lambda better, worse: 0 if better > 3 else (1 if better == 3 else 2)
    )
    plan = auto_seed.selection_plan(semis)
    assert [row.team.seed for row in plan.suggested] == [1, 2, 3, 4]
    assert sorted(team.seed for team in plan.tied_run) == [4, 9], "margin 2 ties 4 with 9"
    assert plan.snapshot is not None

    # Winners 1-0, every other match 0-0: runners-up 4-6 are level across groups and each with
    # the third of its own group, so the tie at the cut shows all six.
    _score_groups(groups_stage, lambda better, worse: 0 if better > 3 else 1)
    plan = auto_seed.selection_plan(semis)
    assert [row.team.seed for row in plan.suggested] == [1, 2, 3, 4]
    assert [team.seed for team in plan.tied_run] == [4, 5, 6, 7, 8, 9]
    assert plan.snapshot.tied_ids == {team.pk for team in plan.tied_run}
    with pytest.raises(auto_seed.AutoSeedTieAtCut):
        auto_seed.auto_seed_from_source(semis)

    # S04: 4 beats 9 by 3, so the runner-up of group 3,4,9 is clear and the cut is not a tie.
    _score_groups(groups_stage, lambda better, worse: 3 if (better, worse) == (4, 9) else 1)
    plan = auto_seed.selection_plan(semis)
    assert [row.team.seed for row in plan.suggested] == [1, 2, 3, 4]
    assert not plan.tied_run
    auto_seed.auto_seed_from_source(semis)
    assert sorted(semis.entries.values_list("team__seed", flat=True)) == [1, 2, 3, 4]


def facet_a_locked_stage_keeps_its_stored_intake_and_says_so(league):
    # V5-5: the page must not show an intake the stage does not use.
    _teams(league, 8)
    series.apply_series(
        league,
        [
            series.Row(name="Groups", kind=series.GROUPS, groups=2),
            series.Row(name="Places", kind=series.ROUND_ROBIN, intake=series.GROUP_TOP, n=2),
        ],
    )
    groups_stage, places = league.stages.order_by("order")
    _score_groups(groups_stage, lambda better, worse: 1)
    auto_seed.auto_seed_from_source(places)
    generate_fixtures(places)
    assert places.matches.exists()
    rows = series.rows_for(league)
    rows[1].intake, rows[1].n = series.BEST_N, 4
    result = series.apply_series(league, rows)
    places.soccer_config.refresh_from_db()
    assert places.soccer_config.takes_to_place == 4
    assert series.rows_for(league)[1].intake == series.GROUP_TOP
    assert any("intake" in note for note in result.notes)


def _ko(size, **kw):
    return series.Row(name="K", kind=series.KNOCKOUT, size=size, **kw)


ADD_STAGE_CASES = [
    # The user's checklist (H-N56 a): the suggestion (kind, size) after the last row.
    ([], (series.SWISS, "4")),
    ([series.Row(name="S", kind=series.SWISS)], (series.KNOCKOUT, "4")),
    ([series.Row(name="R", kind=series.ROUND_ROBIN)], (series.KNOCKOUT, "4")),
    ([series.Row(name="G", kind=series.GROUPS)], (series.KNOCKOUT, "4")),
    # A single round is followed by the next round, and Semi-finals by the Final.
    ([_ko("round:16")], (series.KNOCKOUT, "round:8")),
    ([_ko("round:8")], (series.KNOCKOUT, "round:4")),
    ([_ko("round:4")], (series.KNOCKOUT, "2")),
    # A bracket plays through to the final: nothing follows it.
    ([_ko("8")], None),
    ([_ko("4")], None),
    # Nothing after a stage that plays the final: no round robin, Swiss, semis or quarters.
    ([_ko("2")], None),
    ([_ko("2", third=True)], None),
    ([_ko("page_playoff")], None),
    ([series.Row(name="S", kind=series.SWISS), _ko("4"), _ko("2")], None),
]


def facet_add_stage_suggests_the_matching_next_stage_and_nothing_after_a_final():
    for rows, expected in ADD_STAGE_CASES:
        row = series.next_row(rows)
        if expected is None:
            assert row is None, rows
        else:
            assert (row.kind, row.size) == expected, rows


def facet_a_blank_type_row_is_kept_and_save_asks_for_the_type():
    post = {"s.SR.0.name": "Extra", "s.SR.0.kind": ""}
    (row,) = series.parse_rows(post, "SR")
    assert row.kind == ""
    with pytest.raises(series.SeriesError, match="choose the type"):
        series.check([row])


def facet_a_knockout_reads_no_intake_or_count_from_the_page():
    post = {
        "s.SR.0.name": "Swiss",
        "s.SR.1.name": "Finals",
        "s.SR.1.kind": "knockout",
        "s.SR.1.size": "8",
        "s.SR.1.intake": "group_top",  # stale values of the hidden boxes
        "s.SR.1.n": "4",
    }
    rows = series.parse_rows(post, "SR")
    assert (rows[1].intake, rows[1].n) == (series.BEST_N, None)
    series.check(rows)
    post["s.SR.1.kind"] = "round_robin"
    assert series.parse_rows(post, "SR")[1].n == 4  # another stage still reads its count


def facet_the_tick_belongs_to_the_rows_that_play_a_final():
    ko = series.KNOCKOUT
    shown = {
        size: series.shows_third(series.Row(name="K", kind=ko, size=size))
        for size in ("2", "round:4", "round:8", "round:16", "page_playoff", "4", "8")
    }
    assert shown == {
        "2": True,
        "round:4": False,
        "round:8": False,
        "round:16": False,
        "page_playoff": True,
        "4": True,
        "8": True,
    }
    assert not series.shows_third(series.Row(name="A", kind=series.SWISS))
    # Never ticked on a single round, whatever was posted; on by default on a bracket, off on a
    # plain Final.
    assert not series.third_for(series.Row(name="K", kind=ko, size="round:4", third=True))
    assert series.third_for(series.Row(name="K", kind=ko, size="4"))
    assert not series.third_for(series.Row(name="K", kind=ko, size="2"))
    assert series.third_for(series.Row(name="K", kind=ko, size="2", third=True))


def facet_the_posted_tick_is_read_only_from_a_row_that_carried_it():
    post = {
        "s.SR.0.name": "Final",
        "s.SR.0.kind": "knockout",
        "s.SR.0.size": "2",
        "s.SR.0.third_seen": "1",
        "s.SR.1.name": "Other",
        "s.SR.1.kind": "knockout",
        "s.SR.1.size": "2",
        "s.SR.1.third_seen": "1",
        "s.SR.1.third": "1",
        "s.SR.2.name": "Hidden",
        "s.SR.2.kind": "knockout",
        "s.SR.2.size": "4",
    }
    first, second, hidden = series.parse_rows(post, "SR")
    assert (first.third, second.third, hidden.third) == (False, True, None)
    assert series.third_for(hidden) is True  # a row without the tick keeps the default


# -- copy from league (P-S2) -------------------------------------------------------------------


def facet_copy_from_a_league_lists_sources_replaces_stages_and_never_refuses(league):
    other = _other_league(league, "SE")
    empty = _other_league(league, "SV")
    rescue = LeagueFactory(tournament=league.tournament, abbrev="RL", league_type="rescue")
    series.apply_series(
        other,
        [
            series.Row(name="Swiss", kind=series.SWISS, rounds=5),
            series.Row(name="Semi-finals", kind=series.KNOCKOUT, size="4", third=False),
            series.Row(name="Final", kind=series.KNOCKOUT, size="2", third=True),
        ],
    )
    series.apply_series(rescue, [series.Row(name="x", kind=series.SWISS, rounds=3)])
    assert series.copy_sources(league) == [other]  # not the empty one, not another discipline
    assert empty not in series.copy_sources(league)

    series.apply_series(league, [series.Row(name="Old", kind=series.SWISS, rounds=2)])
    preview = series.copy_preview(other, league)
    assert preview.replaces_line == "Replaces SR's 1 stage: Old (2 rounds)."
    assert preview.copies == ["Swiss (5 rounds)", "Semi-finals", "Final"]
    series.copy_series(other, league)
    names = [s.name for s in league.stages.order_by("order")]
    assert names == ["Swiss", "Semi-finals", "Final"]
    assert [s.name for s in other.stages.order_by("order")] == names  # the source is untouched
    assert league.stages.get(name="Final").soccer_config.knockout_format == "final_third"

    # It never refuses when fixtures exist.
    target = _other_league(league, "TG")
    _teams(target, 4)
    series.apply_series(target, [series.Row(name="Swiss", kind=series.SWISS, rounds=2)])
    assert Match.objects.filter(stage__league=target).exists()
    series.apply_series(empty, [series.Row(name="RR", kind=series.ROUND_ROBIN)])
    assert series.copy_preview(empty, target).fixtures > 0
    series.copy_series(empty, target)
    assert [s.name for s in target.stages.all()] == ["RR"]


def finish_by_seed(stage):
    for match in stage.matches.select_related("home_team", "away_team"):
        report_match(match, *((1, 0) if match.home_team.seed < match.away_team.seed else (0, 1)))


def facet_existing_consolation_keeps_its_source_and_full_place_range(league, left_out):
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
        f"s.SR.{i}.{key}": str(value if value is not None else "")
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
    result = series.apply_series(league, series.parse_rows(posted, "SR"), with_teams=False)
    config.refresh_from_db()
    assert (
        config.seed_source_stage_id,
        config.takes_from_place,
        config.takes_to_place,
        config.takes_left_out,
    ) == (source.pk, 5, 8, left_out)
    assert not result.created


def facet_a_source_chosen_on_the_stage_page_survives_adding_a_stage(league):
    series.apply_series(
        league,
        [
            series.Row(name="Pools", kind=series.GROUPS, groups=2),
            series.Row(name="Pools 2", kind=series.GROUPS, groups=4, intake=series.BEST_N, n=16),
            series.Row(name="Playoff", kind=series.ROUND_ROBIN, intake=series.GROUP_TOP, n=2),
        ],
        with_teams=False,
    )
    pools, _, playoff = league.stages.order_by("order")
    # The stage page points the playoff at the first pools: the top 2 of its 2 groups.
    config = playoff.soccer_config
    config.seed_source_stage, config.takes_to_place = pools, 4
    config.save()
    rows = [*series.rows_for(league), series.Row(name="Final", kind=series.KNOCKOUT, size="2")]
    result = series.apply_series(league, rows, with_teams=False)
    config.refresh_from_db()
    assert (config.seed_source_stage_id, config.takes_to_place) == (pools.pk, 4)
    (final,) = result.created
    assert final.soccer_config.seed_source_stage_id == playoff.pk


def facet_advancing_to_groups_deals_receiving_entries_before_generating_fixtures(league):
    _teams(league, 6)
    series.apply_series(
        league,
        [
            series.Row(name="Opening", kind=series.ROUND_ROBIN),
            series.Row(name="Receiving", kind=series.GROUPS, groups=2, n=6),
        ],
    )
    source, target = league.stages.order_by("order")
    finish_by_seed(source)
    result = auto_seed.auto_seed_from_source(target)
    actual = list(target.entries.order_by("seed").values_list("team__seed", "group"))
    assert actual == series.snake_groups(list(range(1, 7)), 2)
    assert len(result.entries) == 6
    generate_fixtures(target)
    assert target.matches.count() == 6
    assert set(target.matches.values_list("group", flat=True)) == {1, 2}


def facet_group_source_preview_seeding_and_order_follow_receiving_intake(
    league, kind, intake, tiered
):
    _teams(league, 8)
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


@pytest.mark.sweep
def test_the_stage_series_part_1(league):
    """The stage series of the setup wizard, one league per facet, each rolled back (run_facets), so the fixtures are paid for once. (Part 1 of 3.)"""
    run_facets(
        locals(),
        facet_a_series_creates_edits_and_refuses_stages_with_their_intake,
        facet_the_third_place_tick_makes_a_final_and_a_small_final_only_on_a_final,
        facet_three_groups_into_a_knockout_of_four_cut_tier_by_tier,
        facet_a_locked_stage_keeps_its_stored_intake_and_says_so,
    )


@pytest.mark.sweep
def test_the_stage_series_part_2(league):
    """The stage series of the setup wizard, one league per facet, each rolled back (run_facets), so the fixtures are paid for once. (Part 2 of 3.)"""
    run_facets(
        locals(),
        partial(
            facet_group_source_preview_seeding_and_order_follow_receiving_intake,
            kind=series.KNOCKOUT,
            intake=series.GROUP_TOP,
            tiered=True,
        ),
        facet_two_groups_into_a_knockout_deal_rank_and_flag_the_cut,
        facet_copy_from_a_league_lists_sources_replaces_stages_and_never_refuses,
        facet_a_source_chosen_on_the_stage_page_survives_adding_a_stage,
    )


def test_the_stage_series_part_3(league):
    """The stage series of the setup wizard, one league per facet, each rolled back (run_facets), so the fixtures are paid for once. (Part 3 of 3.)"""
    run_facets(
        locals(),
        partial(facet_existing_consolation_keeps_its_source_and_full_place_range, left_out=False),
        partial(facet_existing_consolation_keeps_its_source_and_full_place_range, left_out=True),
        partial(
            facet_group_source_preview_seeding_and_order_follow_receiving_intake,
            kind=series.ROUND_ROBIN,
            intake=series.BEST_N,
            tiered=False,
        ),
        facet_a_series_with_teams_deals_generates_and_enters,
        facet_add_stage_suggests_the_matching_next_stage_and_nothing_after_a_final,
        facet_a_blank_type_row_is_kept_and_save_asks_for_the_type,
        facet_a_knockout_reads_no_intake_or_count_from_the_page,
        facet_the_tick_belongs_to_the_rows_that_play_a_final,
        facet_the_posted_tick_is_read_only_from_a_row_that_carried_it,
        facet_advancing_to_groups_deals_receiving_entries_before_generating_fixtures,
    )
