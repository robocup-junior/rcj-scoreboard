"""Final ranking of a knockout stage (#373, D-KO-2) and shared places (#432)."""

import pytest

from core.models import StageEntry
from core.tests.factories import LeagueFactory, StageEntryFactory, StageFactory, TournamentFactory
from soccer.fixtures.generate import generate_fixtures
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, Match
from soccer.results.stage_ranking import final_ranking, stage_ranking
from soccer.services.auto_seed import auto_seed_from_source
from soccer.tests.factories import (
    MatchFactory,
    SoccerStageConfigFactory,
    make_soccer_stage,
    report_match,
)
from soccer.tests.ranking_helpers import Knockout, S, knockout
from tests.audit_guard import unlogged_writes
from tests.facets import run_facets

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _replay(ko, **kwargs):
    """Report the bracket again: the points of the earlier reports are derived anew."""
    with unlogged_writes("test data: results reported again"):
        Match.objects.filter(stage=ko.stage).update(home_points=None, away_points=None)
    ko.play(**kwargs)


def facet_a_four_team_bracket_ranks_from_still_playing_to_final_and_third_place():
    """The semi-finals stay as they are (2 and 4 lose, 3 beats 2); the two last matches, which
    nothing follows, are played afterwards."""
    ko = knockout(4)
    ko.play(skip={"F", "3RD"}, upsets={"SF2"})
    ranking = ko.ranking()
    assert not ranking.complete and ranking.has_results
    assert [r.place for r in ranking.rows] == [None, None, None, None]
    assert {r.how for r in ranking.rows} == {"Still playing"}

    # The weaker seed wins the final (and the top seed loses it); 2 wins the third-place match.
    _replay(ko, upsets={"SF2", "F"})
    assert ko.ranking().complete
    assert ko.places() == [(1, 3), (2, 1), (3, 2), (4, 4)]
    assert [r.how for r in ko.ranking().rows] == [
        "Won the final",
        "Lost the final",
        "Won the third-place match",
        "Lost the third-place match",
    ]


def facet_forfeit_winners_follow_the_points_and_a_cancelled_final_is_ordered_by_seed():
    forfeited = knockout(4)
    forfeited.play(upsets={"SF2", "F"}, F=S.FORFEITED, **{"3RD": S.WITHDRAWN_FORFEIT})
    assert forfeited.ranking().complete
    assert forfeited.places()[:2] == [(1, 3), (2, 1)]

    ko = knockout(4)
    ko.play(upsets={"SF2"}, F=S.CANCELLED)
    rows = ko.ranking().rows
    assert ko.ranking().complete
    assert [r.place for r in rows[:2]] == [1, 2]
    assert [ko.seed[r.team.id] for r in rows[:2]] == [1, 3]
    assert all("no winner recorded" in r.how for r in rows[:2])


def facet_eight_teams_rank_quarter_final_losers_fifth_to_eighth_even_while_the_semis_are_open():
    ko = knockout(8)
    ko.play(skip={"SF1", "SF2", "F", "3RD"}, upsets={"QF1", "QF4"})  # 8 beats 1, 6 beats 3
    rows = ko.ranking().rows
    assert [r.place for r in rows] == [None] * 4 + [5, 6, 7, 8]
    # The four quarter-final losers, in seed order, whoever they lost to.
    assert [ko.seed[r.team.id] for r in rows[4:]] == [1, 3, 5, 7]


def facet_a_team_with_a_bye_ranks_by_the_round_it_lost_in():
    ko = knockout(8, teams=6, third=False)
    ko.play(upsets={"SF1"})  # seed 1 (a bye in round one) loses its first match
    assert ko.ranking().complete
    # Seed 1 lost a semi-final, so it sits above the quarter-final losers 5 and 6.
    assert ko.places() == [(1, 2), (2, 4), (3, 1), (4, 3), (5, 5), (6, 6)]


def facet_no_matches_gives_an_empty_ranking():
    stage, _ = make_soccer_stage(STAGE_TYPE_SINGLE_ELIM, entries=4, se_bracket_size=4)
    assert final_ranking(stage).rows == []


def _ranked_round_robin(league, team_count):
    """A finished round-robin stage in which team ``i`` beats every team below it."""
    stage, entries = make_soccer_stage(
        STAGE_TYPE_ROUND_ROBIN, entries=team_count, league=league, rr_legs=1
    )
    rank = {e.team_id: e.seed for e in entries}
    generate_fixtures(stage)
    for match in stage.matches.filter(is_bye=False):
        home_better = rank[match.home_team_id] < rank[match.away_team_id]
        report_match(match, *((1, 0) if home_better else (0, 1)))
    return stage, entries


def _sourced(size=4, teams=6, **config):
    league = LeagueFactory(tournament=TournamentFactory())
    source, source_entries = _ranked_round_robin(league, teams)
    stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, name="Finals")
    SoccerStageConfigFactory(stage=stage, se_bracket_size=size, seed_source_stage=source, **config)
    entries = [
        StageEntryFactory(stage=stage, team=e.team, seed=e.seed) for e in source_entries[:size]
    ]
    generate_fixtures(stage)
    return Knockout(stage, entries), source_entries


def facet_teams_that_did_not_qualify_follow_in_source_order_and_losers_follow_the_source_ranking():
    ko, source_entries = _sourced(third_place_match=False)
    ko.play()
    rows = ko.ranking().rows
    assert [r.place for r in rows] == [1, 2, 3, 4, 5, 6]
    outsiders = rows[4:]
    assert [r.team.id for r in outsiders] == [e.team_id for e in source_entries[4:]]
    assert (
        outsiders[0].how
        == f"Did not qualify · {ko.stage.soccer_config.seed_source_stage.name} position 5"
    )
    assert not any(r.shared for r in rows)

    # A seat swap rewrites entry seeds (#375); the source standings still decide.
    third, fourth = ko.stage.entries.get(seed=3), ko.stage.entries.get(seed=4)
    with unlogged_writes("test data: a seat swap"):
        StageEntry.objects.filter(pk=third.pk).update(seed=99)
        StageEntry.objects.filter(pk=fourth.pk).update(seed=3)
        StageEntry.objects.filter(pk=third.pk).update(seed=4)
    rows = ko.ranking().rows
    assert [r.team.id for r in rows[2:4]] == [third.team_id, fourth.team_id]
    assert rows[2].how.endswith(
        "ranked by " + ko.stage.soccer_config.seed_source_stage.name + " position 3"
    )


def facet_a_round_robin_source_uses_the_overall_rank():
    ko, source_entries = _sourced(size=2, teams=3)
    ko.play()
    rows = ko.ranking().rows
    assert [r.team.id for r in rows] == [e.team_id for e in source_entries]
    assert rows[2].place == 3


def facet_stage_ranking_shares_a_place_when_the_standings_cannot_separate_teams():
    league = LeagueFactory(tournament=TournamentFactory())
    stage, _entries = make_soccer_stage(STAGE_TYPE_ROUND_ROBIN, entries=3, league=league, rr_legs=1)
    generate_fixtures(stage)
    for match in stage.matches.filter(is_bye=False):
        report_match(match, 1, 1)  # every game drawn
    rows = stage_ranking(stage)
    assert [r.place for r in rows] == [1, 1, 1]
    assert all(r.shared for r in rows)


def facet_a_page_playoff_of_three_decides_first_to_third():
    ko = knockout(3, knockout_format="page_playoff", third=False)
    ko.play(upsets={"PO"})  # 3 beats 2, then loses to the top seed
    assert ko.ranking().complete
    assert ko.places() == [(1, 1), (2, 3), (3, 2)]
    assert [r.how for r in ko.ranking().rows] == [
        "Won the final",
        "Lost the final",
        "Lost in the play-off",
    ]


def facet_a_page_playoff_of_four_adds_a_third_place_match_and_stays_open_until_played():
    ko = knockout(4, knockout_format="page_playoff", third=True)
    ko.play(skip={"PO", "F", "3RD"})
    assert [r.place for r in ko.ranking().rows] == [None] * 4
    assert not ko.ranking().complete
    _replay(ko, upsets={"F"})
    # 2 beat 3 in the play-off and then 1 in the final; 3 beat seed 4 for third.
    assert ko.places() == [(1, 2), (2, 1), (3, 3), (4, 4)]
    assert ko.ranking().rows[2].how == "Won the third-place match"


def facet_final_and_third_place_mirrors_the_german_open_finals_and_a_cancelled_third_place():
    ko = knockout(4, knockout_format="final_third", third=True)
    ko.play(**{"3RD": S.CANCELLED})
    rows = ko.ranking().rows
    assert [(r.place, "no winner recorded" in r.how) for r in rows] == [
        (1, False),
        (2, False),
        (3, True),
        (4, True),
    ]
    assert [ko.seed[r.team.id] for r in rows[2:]] == [3, 4]
    # German Open 2026, 2vs2 finals: both away teams won (final 2:3, third place 9:17).
    ko = knockout(4, knockout_format="final_third", third=True)
    ko.play(upsets={"F", "3RD"})
    assert ko.ranking().complete
    assert ko.places() == [(1, 2), (2, 1), (3, 4), (4, 3)]


def facet_a_reopened_semi_final_leaves_the_final_ranking_readable():
    """The final's teams come from another stage; one of them is playing there again."""
    semis = _semis()
    semis.play()
    final = StageFactory(
        league=semis.stage.league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=semis.stage.order + 1
    )
    SoccerStageConfigFactory(
        stage=final, se_bracket_size=2, third_place_match=False, seed_source_stage=semis.stage
    )
    auto_seed_from_source(final)
    generate_fixtures(final)
    with unlogged_writes("test data: a reopened match"):
        semis.stage.matches.filter(code__endswith=":SF1").update(
            status=S.SCHEDULED, home_goals=None, away_goals=None, home_points=None, away_points=None
        )
    rows = final_ranking(final).rows
    assert [r.how for r in rows[:2]] == ["Still playing"] * 2


def _semis(**kw):
    return knockout(4, third=False, knockout_format="single_round", **kw)


def facet_a_single_round_ranks_winners_above_losers_each_half_in_the_prior_order():
    """A stage that plays one round (P-S2b); its two matches are reported again in each state."""
    ko = _semis()
    ko.play(skip={"SF2"})
    rows = ko.ranking().rows
    assert not ko.ranking().complete
    # The two teams still playing are listed first; SF1's winner and loser follow.
    assert [r.place for r in rows] == [None, None, 3, 4]
    assert [ko.seed[r.team.id] for r in rows[2:]] == [1, 4]

    _replay(ko, upsets={"SF2"})  # 3 beats 2: winners 1 and 3, losers 2 and 4
    rows = ko.ranking().rows
    assert ko.places() == [(1, 1), (2, 3), (3, 2), (4, 4)]
    assert not any(r.shared for r in rows)
    assert rows[2].how == "Lost in the semi-finals · ranked by seed 2"

    # A final without the tick after the semis keeps the losers in seed order.
    final = StageFactory(
        league=ko.stage.league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=ko.stage.order + 1
    )
    SoccerStageConfigFactory(
        stage=final,
        se_bracket_size=2,
        third_place_match=False,
        seed_source_stage=ko.stage,
        takes_from_place=1,
        takes_to_place=2,
    )
    auto_seed_from_source(final)
    generate_fixtures(final)
    for match in final.matches.all():
        report_match(match, 1, 0)
    rows = final_ranking(final).rows
    assert [ko.seed[r.team.id] for r in rows] == [1, 3, 2, 4]
    assert [r.place for r in rows] == [1, 2, 3, 4]
    assert not any(r.shared for r in rows)

    _replay(ko, upsets={"SF1", "SF2"})  # 4 beats 1, 3 beats 2
    assert ko.ranking().complete
    # Winners 3 and 4 first (seed order), then the losers 1 and 2 (seed order).
    assert ko.places() == [(1, 3), (2, 4), (3, 1), (4, 2)]
    assert [r.how.split(" ·")[0] for r in ko.ranking().rows] == [
        "Won the semi-finals",
        "Won the semi-finals",
        "Lost in the semi-finals",
        "Lost in the semi-finals",
    ]


def facet_a_match_whose_code_names_no_round_ranks_its_winner_above_its_loser():
    stage, entries = make_soccer_stage(STAGE_TYPE_SINGLE_ELIM, entries=4, se_bracket_size=2)
    one, two, three, four = (entry.team for entry in entries)

    def ranking():
        return [(r.place, r.team, r.how.split(" ·")[0]) for r in final_ranking(stage).rows]

    imported = MatchFactory(stage=stage, code="X#2:145", home_team=one, away_team=two)
    report_match(imported, 0, 5)
    # The only match of the stage is its final.
    assert ranking()[:2] == [(1, two, "Won the final"), (2, one, "Lost the final")]

    by_hand = MatchFactory(stage=stage, code="F1", home_team=three, away_team=four)
    report_match(by_hand, 1, 0)
    assert ranking() == [
        (1, two, f"Won match {imported.number}"),
        (2, three, f"Won match {by_hand.number}"),
        (3, one, f"Lost match {imported.number}"),
        (4, four, f"Lost match {by_hand.number}"),
    ]


def facet_teams_that_the_earlier_stage_could_not_separate_share_a_place():
    with unlogged_writes("test data: entries without a seed"):
        ko = _semis(seeded=False)
    for match in ko.stage.matches.order_by("sequence"):
        report_match(match, 1, 0)  # the home side wins both
    rows = ko.ranking().rows
    assert [r.place for r in rows] == [1, 1, 3, 3]
    assert all(r.shared for r in rows)


def facet_a_team_whose_level_neighbour_qualified_has_its_place_alone():
    league = LeagueFactory(tournament=TournamentFactory())
    source, entries = make_soccer_stage(STAGE_TYPE_ROUND_ROBIN, entries=3, league=league, rr_legs=1)
    generate_fixtures(source)
    for match in source.matches.filter(is_bye=False):
        report_match(match, 0, 0)
    assert [r.place for r in stage_ranking(source)] == [1, 1, 1]
    final = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, order=source.order + 1)
    SoccerStageConfigFactory(stage=final, se_bracket_size=2, seed_source_stage=source)
    for entry in entries[:2]:
        StageEntryFactory(stage=final, team=entry.team, seed=entry.seed)
    [match] = generate_fixtures(final)
    report_match(match, 1, 0)
    assert [(r.place, r.shared) for r in final_ranking(final).rows] == [
        (1, False),
        (2, False),
        (3, False),
    ]


def test_the_final_ranking_part_1():
    """Final ranking: one bracket per facet, each rolled back (run_facets), so the per-test cost is paid once. (Part 1 of 2.)"""
    run_facets(
        locals(),
        facet_a_four_team_bracket_ranks_from_still_playing_to_final_and_third_place,
        facet_forfeit_winners_follow_the_points_and_a_cancelled_final_is_ordered_by_seed,
        facet_a_team_with_a_bye_ranks_by_the_round_it_lost_in,
        facet_a_page_playoff_of_three_decides_first_to_third,
        facet_a_match_whose_code_names_no_round_ranks_its_winner_above_its_loser,
        facet_a_single_round_ranks_winners_above_losers_each_half_in_the_prior_order,
        facet_teams_that_the_earlier_stage_could_not_separate_share_a_place,
        facet_a_team_whose_level_neighbour_qualified_has_its_place_alone,
    )


def test_the_final_ranking_part_2():
    """Final ranking: one bracket per facet, each rolled back (run_facets), so the per-test cost is paid once. (Part 2 of 2.)"""
    run_facets(
        locals(),
        facet_eight_teams_rank_quarter_final_losers_fifth_to_eighth_even_while_the_semis_are_open,
        facet_no_matches_gives_an_empty_ranking,
        facet_teams_that_did_not_qualify_follow_in_source_order_and_losers_follow_the_source_ranking,
        facet_a_round_robin_source_uses_the_overall_rank,
        facet_a_reopened_semi_final_leaves_the_final_ranking_readable,
        facet_stage_ranking_shares_a_place_when_the_standings_cannot_separate_teams,
        facet_a_page_playoff_of_four_adds_a_third_place_match_and_stays_open_until_played,
        facet_final_and_third_place_mirrors_the_german_open_finals_and_a_cancelled_third_place,
    )
