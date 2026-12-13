"""The stage series of the setup wizard (S13, S28): creating, editing, intake and fixtures."""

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

pytestmark = pytest.mark.django_db


@pytest.fixture
def soccer_league(tournament):
    wizard.enable(tournament)
    return LeagueFactory(tournament=tournament, abbrev="SR", name="Soccer Rest")


def _teams(league, n):
    return [TeamFactory(league=league, name=f"T{i}", seed=i) for i in range(1, n + 1)]


def _groups(final="4"):
    return [
        series.Row(name="Groups", kind=series.GROUPS, groups=2),
        series.Row(name="Finals", kind=series.KNOCKOUT, size=final),
    ]


def test_a_series_makes_stages_in_order_with_their_intake(soccer_league):
    rows = [
        series.Row(name="Swiss", kind=series.SWISS, rounds=4),
        series.Row(name="Round robin", kind=series.ROUND_ROBIN, intake=series.BEST_N, n=6),
        series.Row(name="Finals", kind=series.KNOCKOUT, size="4"),
    ]
    result = series.apply_series(soccer_league, rows)
    swiss, rr, finals = soccer_league.stages.order_by("order")
    assert [s.stage_type for s in (swiss, rr, finals)] == ["swiss", "round_robin", "single_elim"]
    assert swiss.soccer_config.swiss_rounds == 4
    assert rr.soccer_config.seed_source_stage == swiss and rr.soccer_config.takes_to_place == 6
    assert finals.soccer_config.seed_source_stage == rr
    assert finals.soccer_config.takes_to_place == 4  # a knockout takes what it needs
    assert len(result.created) == 3
    # The knockout's bracket slots are planned ahead (no teams yet).
    assert finals.matches.exists()
    assert "No teams yet" in " ".join(result.notes)


def test_saving_again_edits_and_never_duplicates(soccer_league):
    series.apply_series(soccer_league, [series.Row(name="Swiss", kind=series.SWISS, rounds=3)])
    rows = series.rows_for(soccer_league)
    rows[0].name = "Swiss opening"
    rows.append(series.Row(name="Finals", kind=series.KNOCKOUT, size="2"))
    result = series.apply_series(soccer_league, rows)
    assert result.renamed == 1 and len(result.created) == 1
    again = series.apply_series(soccer_league, series.rows_for(soccer_league))
    assert not again.created and not again.renamed
    assert list(soccer_league.stages.order_by("order").values_list("name", flat=True)) == [
        "Swiss opening",
        "Finals",
    ]


def test_existing_stage_type_is_not_changed_here(soccer_league):
    series.apply_series(soccer_league, [series.Row(name="Swiss", kind=series.SWISS, rounds=3)])
    rows = series.rows_for(soccer_league)
    rows[0].kind = series.ROUND_ROBIN
    result = series.apply_series(soccer_league, rows)
    assert soccer_league.stages.get().stage_type == "swiss"
    assert any("not changed" in n for n in result.notes)


def test_group_phase_deals_teams_to_level_groups_and_plays_each_group(soccer_league):
    _teams(soccer_league, 8)
    result = series.apply_series(soccer_league, _groups())
    groups_stage = soccer_league.stages.get(order=1)
    assert groups_stage.stage_type == "round_robin"  # a group phase is round-robin groups
    by_group = {}
    for entry in groups_stage.entries.select_related("team"):
        by_group.setdefault(entry.group, []).append(entry.team.seed)
    # Seeds 1..8 snake over two groups: 1,4,5,8 and 2,3,6,7.
    assert {k: sorted(v) for k, v in by_group.items()} == {1: [1, 4, 5, 8], 2: [2, 3, 6, 7]}
    assert result.entered == 8 and result.generated == ["Groups"]
    # 4 teams per group, single round robin: 6 matches each.
    assert Match.objects.filter(stage=groups_stage).count() == 12
    assert set(Match.objects.filter(stage=groups_stage).values_list("group", flat=True)) == {1, 2}


def _play_groups(stage):
    """The better seed (lower number) wins every match 1-0."""
    reporter = UserFactory()
    for match in Match.objects.filter(stage=stage).select_related("home_team", "away_team"):
        home_wins = match.home_team.seed < match.away_team.seed
        match.home_goals, match.away_goals = (1, 0) if home_wins else (0, 1)
        match.status = Match.Status.COMPLETED
        match.reported_by, match.reported_at = reporter, timezone.now()
        match.save()


def test_a_knockout_takes_the_groups_winners_first_then_the_runners_up(soccer_league):
    _teams(soccer_league, 8)
    series.apply_series(soccer_league, _groups())
    groups_stage, finals = soccer_league.stages.order_by("order")
    assert finals.soccer_config.takes_to_place == 4  # its size
    _play_groups(groups_stage)
    rows = auto_seed.source_ranking(groups_stage)
    # Firsts of the groups come before the seconds: seeds 1 and 2, then the two runners-up.
    assert [row.team.seed for row in rows[:2]] == [1, 2]
    assert sorted(row.team.seed for row in rows[2:4]) == [3, 4]
    auto_seed.auto_seed_from_source(finals)
    taken = sorted(finals.entries.values_list("team__seed", flat=True))
    assert taken == [1, 2, 3, 4]  # not the overall best four by points alone


def test_a_knockout_after_three_groups_takes_the_winners_and_the_best_runner_up(soccer_league):
    # S04: tier by tier, also when the knockout is not a multiple of the groups.
    _teams(soccer_league, 9)
    series.apply_series(
        soccer_league,
        [
            series.Row(name="Groups", kind=series.GROUPS, groups=3),
            series.Row(name="Semi-finals", kind=series.KNOCKOUT, size="4"),
        ],
    )
    groups_stage, semis = soccer_league.stages.order_by("order")
    assert semis.soccer_config.takes_to_place == 4
    # Groups 1,6,7 / 2,5,8 / 3,4,9: the better seed wins 1-0, but 4 beats 9 by 3.
    for match in Match.objects.filter(stage=groups_stage).select_related("home_team", "away_team"):
        seeds = {match.home_team.seed, match.away_team.seed}
        margin = 3 if seeds == {4, 9} else 1
        home_wins = match.home_team.seed < match.away_team.seed
        report_match(match, *((margin, 0) if home_wins else (0, margin)))
    plan = auto_seed.selection_plan(semis)
    assert [row.team.seed for row in plan.suggested] == [1, 2, 3, 4]
    assert not plan.tied_run
    auto_seed.auto_seed_from_source(semis)
    assert sorted(semis.entries.values_list("team__seed", flat=True)) == [1, 2, 3, 4]


def test_level_runners_up_of_different_groups_are_a_tie_at_the_cut(soccer_league):
    # 3 groups into a knockout of 4: the best runner-up goes on. Every match is won 1-0, so
    # the three runners-up have the same record and only the team id would order them.
    _teams(soccer_league, 9)
    series.apply_series(
        soccer_league,
        [
            series.Row(name="Groups", kind=series.GROUPS, groups=3),
            series.Row(name="Semi-finals", kind=series.KNOCKOUT, size="4"),
        ],
    )
    groups_stage, semis = soccer_league.stages.order_by("order")
    for match in Match.objects.filter(stage=groups_stage).select_related("home_team", "away_team"):
        home_wins = match.home_team.seed < match.away_team.seed
        report_match(match, *((1, 0) if home_wins else (0, 1)))
    plan = auto_seed.selection_plan(semis)
    assert [row.team.seed for row in plan.suggested[:3]] == [1, 2, 3]
    assert sorted(team.seed for team in plan.tied_run) == [4, 5, 6]


def test_a_tie_inside_the_group_of_the_best_runner_up_is_a_tie_at_the_cut(soccer_league):
    # 3 groups into a knockout of 4: group 3,4,9 sends its runner-up, who drew with its third.
    _teams(soccer_league, 9)
    series.apply_series(
        soccer_league,
        [
            series.Row(name="Groups", kind=series.GROUPS, groups=3),
            series.Row(name="Semi-finals", kind=series.KNOCKOUT, size="4"),
        ],
    )
    groups_stage, semis = soccer_league.stages.order_by("order")
    # Groups 1,6,7 / 2,5,8 / 3,4,9: the winners win 2-0 (3 wins 1-0), the others draw 0-0.
    for match in Match.objects.filter(stage=groups_stage).select_related("home_team", "away_team"):
        seeds = {match.home_team.seed, match.away_team.seed}
        winner = min(seeds)
        if winner > 3:
            report_match(match, 0, 0)
            continue
        margin = 1 if winner == 3 else 2
        report_match(match, *((margin, 0) if match.home_team.seed == winner else (0, margin)))
    plan = auto_seed.selection_plan(semis)
    assert [row.team.seed for row in plan.suggested] == [1, 2, 3, 4]
    assert sorted(team.seed for team in plan.tied_run) == [4, 9]
    assert plan.snapshot is not None
    with pytest.raises(auto_seed.AutoSeedTieAtCut):
        auto_seed.auto_seed_from_source(semis)


def test_a_tie_between_groups_and_one_inside_a_group_both_show_at_the_cut(soccer_league):
    # 3 groups into a knockout of 4 (groups 1,6,7 / 2,5,8 / 3,4,9): every winner wins 1-0, every
    # other match is 0-0. The runners-up 4, 5 and 6 are level across groups, and each of them is
    # level with the third of its own group (9, 8, 7), who could be that group's runner-up: the
    # tie at the cut shows all six.
    _teams(soccer_league, 9)
    series.apply_series(
        soccer_league,
        [
            series.Row(name="Groups", kind=series.GROUPS, groups=3),
            series.Row(name="Semi-finals", kind=series.KNOCKOUT, size="4"),
        ],
    )
    groups_stage, semis = soccer_league.stages.order_by("order")
    for match in Match.objects.filter(stage=groups_stage).select_related("home_team", "away_team"):
        winner = min(match.home_team.seed, match.away_team.seed)
        if winner > 3:
            report_match(match, 0, 0)
        else:
            report_match(match, *((1, 0) if match.home_team.seed == winner else (0, 1)))
    plan = auto_seed.selection_plan(semis)
    assert [row.team.seed for row in plan.suggested] == [1, 2, 3, 4]
    assert [team.seed for team in plan.tied_run] == [4, 5, 6, 7, 8, 9]
    assert plan.snapshot.tied_ids == {team.pk for team in plan.tied_run}


def test_best_n_of_a_plain_stage_is_unchanged(soccer_league):
    teams = _teams(soccer_league, 4)
    rows = [
        series.Row(name="RR", kind=series.ROUND_ROBIN),
        series.Row(name="Final", kind=series.KNOCKOUT, size="2"),
    ]
    series.apply_series(soccer_league, rows)
    first, final = soccer_league.stages.order_by("order")
    assert first.entries.count() == len(teams) and not first.entries.filter(group__isnull=False)
    _play_groups(first)
    auto_seed.auto_seed_from_source(final)
    assert sorted(final.entries.values_list("team__seed", flat=True)) == [1, 2]


def test_a_series_that_does_not_fit_is_refused_with_every_problem(soccer_league):
    rows = [
        series.Row(name="Swiss", kind=series.SWISS),
        series.Row(name="RR", kind=series.ROUND_ROBIN, intake=series.GROUP_TOP, n=2),
        series.Row(name="Last", kind=series.ROUND_ROBIN, n=0),
    ]
    with pytest.raises(series.SeriesError) as error:
        series.apply_series(soccer_league, rows)
    assert "group phase just before" in str(error.value)
    assert "best N needs a number of 1 or more" in str(error.value)
    assert not soccer_league.stages.exists()


def test_a_knockout_has_no_intake_to_mismatch(soccer_league):
    # A stale count or "top K" never refuses a knockout: it takes its size (S04).
    rows = [
        series.Row(name="Swiss", kind=series.SWISS),
        series.Row(name="Finals", kind=series.KNOCKOUT, size="8", intake=series.GROUP_TOP, n=3),
    ]
    series.apply_series(soccer_league, rows)
    finals = soccer_league.stages.get(name="Finals")
    assert finals.soccer_config.takes_to_place == 8
    assert series.rows_for(soccer_league)[1].n is None


def test_swiss_first_stage_gets_round_one_when_teams_exist(soccer_league):
    _teams(soccer_league, 6)
    result = series.apply_series(soccer_league, [series.Row(name="Swiss", kind=series.SWISS)])
    swiss = soccer_league.stages.get()
    assert result.generated == ["Swiss"]
    assert Match.objects.filter(stage=swiss).count() >= 3  # round 1, and the rounds ahead
    assert swiss.soccer_config.swiss_rounds == series.suggested_rounds(6)


def test_too_few_teams_keep_the_structure_and_say_why(soccer_league):
    _teams(soccer_league, 1)
    result = series.apply_series(soccer_league, [series.Row(name="RR", kind=series.ROUND_ROBIN)])
    assert soccer_league.stages.count() == 1
    assert not result.generated and any("not generated" in n for n in result.notes)
    assert StageEntry.objects.count() == 1


def test_group_count_survives_before_teams_exist(soccer_league):
    series.apply_series(soccer_league, _groups())
    rows = series.rows_for(soccer_league)
    assert rows[0].kind == series.GROUPS and rows[0].groups == 2
    assert rows[1].kind == series.KNOCKOUT


def _draw_groups(stage):
    reporter = UserFactory()
    for match in Match.objects.filter(stage=stage):
        match.home_goals = match.away_goals = 0
        match.status = Match.Status.COMPLETED
        match.reported_by, match.reported_at = reporter, timezone.now()
        match.save()


def test_a_tie_at_the_cut_inside_a_group_is_flagged_like_the_stage_cut(soccer_league):
    _teams(soccer_league, 8)
    series.apply_series(soccer_league, _groups())
    groups_stage, finals = soccer_league.stages.order_by("order")
    _draw_groups(groups_stage)  # every team of a group is level: place 2 and 3 tie
    plan = auto_seed.selection_plan(finals)
    assert plan.tied_run and plan.snapshot is not None
    assert plan.snapshot.tied_ids == {t.pk for t in plan.tied_run}
    with pytest.raises(auto_seed.AutoSeedTieAtCut):
        auto_seed.auto_seed_from_source(finals)


def test_a_clean_cut_inside_the_groups_is_not_flagged(soccer_league):
    _teams(soccer_league, 8)
    series.apply_series(soccer_league, _groups())
    groups_stage, finals = soccer_league.stages.order_by("order")
    _play_groups(groups_stage)
    plan = auto_seed.selection_plan(finals)
    assert not plan.tied_run and plan.snapshot is None


def test_a_group_less_entry_does_not_rank_every_team_twice(soccer_league):
    # V5-6: group None used to mean "no filter" and ranked every team again.
    _teams(soccer_league, 8)
    series.apply_series(soccer_league, _groups())
    groups_stage = soccer_league.stages.get(order=1)
    _play_groups(groups_stage)
    extra = TeamFactory(league=soccer_league, name="Late", seed=9)
    StageEntry.objects.create(stage=groups_stage, team=extra, group=None)
    rows = auto_seed.source_ranking(groups_stage)
    teams = [row.team.pk for row in rows]
    assert len(teams) == len(set(teams)) == 8
    assert [r.rank for r in rows] == list(range(1, 9))


def test_a_locked_stage_keeps_its_stored_intake_and_says_so(soccer_league):
    # V5-5: the page must not show an intake the stage does not use.
    _teams(soccer_league, 8)
    series.apply_series(
        soccer_league,
        [
            series.Row(name="Groups", kind=series.GROUPS, groups=2),
            series.Row(name="Places", kind=series.ROUND_ROBIN, intake=series.GROUP_TOP, n=2),
        ],
    )
    groups_stage, places = soccer_league.stages.order_by("order")
    _play_groups(groups_stage)
    auto_seed.auto_seed_from_source(places)
    generate_fixtures(places)
    assert places.matches.exists()
    rows = series.rows_for(soccer_league)
    rows[1].intake, rows[1].n = series.BEST_N, 4
    result = series.apply_series(soccer_league, rows)
    places.soccer_config.refresh_from_db()
    assert places.soccer_config.takes_to_place == 4
    assert series.rows_for(soccer_league)[1].intake == series.GROUP_TOP
    assert any("intake" in note for note in result.notes)


def test_saving_a_knockout_again_says_nothing_about_its_intake(soccer_league):
    _teams(soccer_league, 8)
    series.apply_series(soccer_league, _groups())
    _groups_stage, finals = soccer_league.stages.order_by("order")
    assert finals.matches.exists()  # the planned bracket locks it
    meta = wizard.series_meta(soccer_league.tournament)
    meta[str(finals.pk)] = {"intake": series.GROUP_TOP, "k": 2}  # stored before S04
    wizard.save_series_meta(soccer_league.tournament, meta)
    result = series.apply_series(soccer_league, series.rows_for(soccer_league))
    assert not any("intake" in note for note in result.notes)


def _after(*rows):
    return series.next_row(list(rows))


def _ko(size, **kw):
    return series.Row(name="K", kind=series.KNOCKOUT, size=size, **kw)


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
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
    ],
)
def test_add_stage_suggests_the_matching_next_stage_and_nothing_after_a_final(rows, expected):
    row = series.next_row(rows)
    if expected is None:
        assert row is None
    else:
        assert (row.kind, row.size) == expected


def test_a_blank_type_row_is_kept_and_save_asks_for_the_type():
    post = {"s.SR.0.name": "Extra", "s.SR.0.kind": ""}
    (row,) = series.parse_rows(post, "SR")
    assert row.kind == ""
    with pytest.raises(series.SeriesError, match="choose the type"):
        series.check([row])


def test_a_knockout_reads_no_intake_or_count_from_the_page():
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


# -- the third-place tick (P-S2) ---------------------------------------------------------------


def test_the_final_with_the_tick_is_saved_as_a_final_and_a_small_final(soccer_league):
    rows = [
        series.Row(name="Swiss", kind=series.SWISS, rounds=3),
        series.Row(name="Semi-finals", kind=series.KNOCKOUT, size="4", third=False),
        series.Row(name="Final", kind=series.KNOCKOUT, size="2", third=True),
    ]
    series.apply_series(soccer_league, rows)
    semis, final = list(soccer_league.stages.order_by("order"))[1:]
    assert final.soccer_config.knockout_format == "final_third"
    assert final.soccer_config.se_bracket_size == 4
    assert final.soccer_config.takes_to_place == 4  # the 2 winners and the 2 losers
    assert semis.soccer_config.third_place_match is False
    # It reads back as the same row: the Final with the tick on.
    back = series.rows_for(soccer_league)[-1]
    assert (back.size, series.third_for(back)) == ("2", True)


def test_the_final_without_the_tick_takes_two_teams(soccer_league):
    rows = [
        series.Row(name="Swiss", kind=series.SWISS, rounds=3),
        series.Row(name="Final", kind=series.KNOCKOUT, size="2", third=False),
    ]
    series.apply_series(soccer_league, rows)
    final = soccer_league.stages.order_by("order").last()
    assert (final.soccer_config.knockout_format, final.soccer_config.takes_to_place) == (
        "bracket",
        2,
    )


def test_a_plain_final_with_the_stored_default_flag_is_not_turned_into_a_final_and_third(
    soccer_league,
):
    series.apply_series(
        soccer_league,
        [series.Row(name="Swiss", kind=series.SWISS, rounds=3)],
    )
    series.apply_series(
        soccer_league,
        [*series.rows_for(soccer_league), series.Row(name="F", kind="knockout", size="2")],
    )
    final = soccer_league.stages.order_by("order").last()
    assert final.soccer_config.knockout_format == "bracket"
    assert not series.rows_for(soccer_league)[-1].third


def test_the_tick_belongs_to_the_rows_that_play_a_final():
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


def test_a_semi_finals_row_stores_a_single_round_and_never_a_third_place(soccer_league):
    series.apply_series(
        soccer_league,
        [
            series.Row(name="Swiss", kind=series.SWISS, rounds=3),
            series.Row(name="Semis", kind=series.KNOCKOUT, size="round:4", third=True),
            series.Row(name="Final", kind=series.KNOCKOUT, size="2", third=True),
        ],
    )
    _swiss, semis, final = soccer_league.stages.order_by("order")
    assert (semis.soccer_config.knockout_format, semis.soccer_config.se_bracket_size) == (
        "single_round",
        4,
    )
    assert not semis.soccer_config.third_place_match
    assert semis.soccer_config.takes_to_place == 4
    assert [m.code.rsplit(":", 1)[1] for m in semis.matches.order_by("sequence")] == ["SF1", "SF2"]
    # The Final with the tick takes the 2 winners and the 2 losers: places 1-4 of the semis.
    assert (final.soccer_config.knockout_format, final.soccer_config.takes_to_place) == (
        "final_third",
        4,
    )
    rows = series.rows_for(soccer_league)
    assert [r.size for r in rows[1:]] == ["round:4", "2"]
    assert not rows[1].third and rows[2].third


def test_the_posted_tick_is_read_only_from_a_row_that_carried_it():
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


def test_copy_sources_are_the_other_leagues_of_the_same_discipline_with_stages(soccer_league):
    other = LeagueFactory(tournament=soccer_league.tournament, abbrev="SE", name="Soccer Entry")
    empty = LeagueFactory(tournament=soccer_league.tournament, abbrev="SV", name="Vision")
    rescue = LeagueFactory(tournament=soccer_league.tournament, abbrev="RL", league_type="rescue")
    series.apply_series(other, [series.Row(name="Swiss", kind=series.SWISS, rounds=3)])
    series.apply_series(rescue, [series.Row(name="x", kind=series.SWISS, rounds=3)])
    assert series.copy_sources(soccer_league) == [other]
    assert empty not in series.copy_sources(soccer_league)


def test_copy_replaces_the_stages_and_the_preview_names_them(soccer_league):
    source = LeagueFactory(tournament=soccer_league.tournament, abbrev="SE", name="Soccer Entry")
    series.apply_series(
        source,
        [
            series.Row(name="Swiss", kind=series.SWISS, rounds=5),
            series.Row(name="Semi-finals", kind=series.KNOCKOUT, size="4", third=False),
            series.Row(name="Final", kind=series.KNOCKOUT, size="2", third=True),
        ],
    )
    series.apply_series(soccer_league, [series.Row(name="Old", kind=series.SWISS, rounds=2)])
    preview = series.copy_preview(source, soccer_league)
    assert preview.replaces_line == "Replaces SR's 1 stage: Old (2 rounds)."
    assert preview.copies == ["Swiss (5 rounds)", "Semi-finals", "Final"]
    series.copy_series(source, soccer_league)
    names = [s.name for s in soccer_league.stages.order_by("order")]
    assert names == ["Swiss", "Semi-finals", "Final"]
    assert [s.name for s in source.stages.order_by("order")] == names  # the source is untouched
    final = soccer_league.stages.get(name="Final")
    assert final.soccer_config.knockout_format == "final_third"


def test_copy_never_refuses_when_fixtures_exist(soccer_league):
    source = LeagueFactory(tournament=soccer_league.tournament, abbrev="SE", name="Soccer Entry")
    series.apply_series(source, [series.Row(name="RR", kind=series.ROUND_ROBIN)])
    _teams(soccer_league, 4)
    series.apply_series(soccer_league, [series.Row(name="Swiss", kind=series.SWISS, rounds=2)])
    assert Match.objects.filter(stage__league=soccer_league).exists()
    assert series.copy_preview(source, soccer_league).fixtures > 0
    series.copy_series(source, soccer_league)
    assert [s.name for s in soccer_league.stages.all()] == ["RR"]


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


def test_a_source_chosen_on_the_stage_page_survives_adding_a_stage(league):
    teams(league, 16)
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
