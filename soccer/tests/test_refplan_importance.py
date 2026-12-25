"""The one match importance value (soccer.importance): knockout, standings, override."""

import pytest

from core.tests.factories import StageEntryFactory, StageRoundFactory, TeamFactory
from soccer.importance import (
    DECISIVE_SCORE,
    ImportanceContext,
    _Outlook,
    match_importance,
)
from soccer.models import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS
from soccer.schedule.rest_resolution import _standing_lookup
from soccer.tests.factories import MatchFactory, feed_cut, make_soccer_stage, report_match
from tests.facets import facet

pytestmark = pytest.mark.django_db


def _knockout(label, stage=None, **kwargs):
    stage = stage or make_soccer_stage(STAGE_TYPE_SINGLE_ELIM)[0]
    code = f"S{stage.pk}#1:{label}"
    return MatchFactory(stage=stage, code=code, home_team=None, away_team=None, **kwargs)


def _swiss(index, stage=None, **kwargs):
    if stage is None:
        stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, swiss_rounds=4)
    rnd = StageRoundFactory(stage=stage, index=index)
    return MatchFactory(stage=stage, stage_round=rnd, **kwargs)


def facet_knockout_tiers_by_round_and_all_important():
    stage = make_soccer_stage(STAGE_TYPE_SINGLE_ELIM)[0]
    found = {
        label: match_importance(_knockout(label, stage))
        for label in ("F", "3RD", "SF1", "QF2", "R16:3", "R32:1")
    }
    assert {label: i.value for label, i in found.items()} == {
        "F": 1.0,
        "3RD": 0.8,
        "SF1": 0.8,
        "QF2": 0.6,
        "R16:3": 0.5,
        "R32:1": 0.5,
    }
    assert found["F"].why == "Final"
    assert all(i.important for i in found.values())


# Pure standings logic, 4 teams, 2 qualify, a win is 3 points, hand-checked.
# points = {team: points now}, remaining = {team: matches left}. Floor = points, ceiling =
# points + 3 * remaining. Clinched: fewer than 2 others can reach the floor. Eliminated:
# 2 others are already above the ceiling.
def _outlook(points, remaining, qualifiers=2):
    return _Outlook(qualifiers, qualifiers, points, remaining, win=3, loss=0)


def facet_a_team_that_has_clinched_is_not_flipped():
    # A 9, B 9, C 0, D 0, one match each left. A: only B (ceiling 12) can reach 9: 1 < 2.
    o = _outlook({"A": 9, "B": 9, "C": 0, "D": 0}, dict.fromkeys("ABCD", 1))
    assert o.clinched("A") and o.clinched("B")
    assert not o.can_flip("A", "B") and not o.can_flip("B", "A")


def facet_a_team_that_is_eliminated_is_not_flipped():
    # Same table: C and D can reach 3 at most; A and B are already above that.
    o = _outlook({"A": 9, "B": 9, "C": 0, "D": 0}, dict.fromkeys("ABCD", 1))
    assert o.eliminated("C") and o.eliminated("D")
    assert not o.can_flip("C", "D") and not o.can_flip("D", "C")


def facet_the_cut_line_teams_are_flipped_in_the_last_round():
    # A 6, B 3, C 3, D 0, one match left each (A-D and B-C).
    o = _outlook({"A": 6, "B": 3, "C": 3, "D": 0}, dict.fromkeys("ABCD", 1))
    assert not o.clinched("A")  # B and C can still tie 6 (ceiling 6 each)
    assert o.can_flip("A", "D")  # a win makes 9: nobody can reach it
    assert o.can_flip("B", "C")  # a loss leaves B on 3 with A and C (6) above
    assert o.can_flip("D", "A")  # a loss to A: A 9, B and C already above 0


def facet_an_early_round_cannot_flip_anyone():
    o = _outlook(dict.fromkeys("ABCD", 0), dict.fromkeys("ABCD", 3))
    assert not any(o.can_flip(a, b) for a, b in (("A", "B"), ("B", "A"), ("C", "D")))


def facet_a_match_decides_nothing_when_everybody_qualifies():
    stage, _ = make_soccer_stage()
    feed_cut(stage, 4)
    teams = [TeamFactory(league=stage.league) for _ in range(4)]
    for team in teams:
        StageEntryFactory(stage=stage, team=team)
    match = MatchFactory(stage=stage, home_team=teams[0], away_team=teams[1])
    assert match_importance(match).value == 0.2


def _table(stage_type=None, **config):
    """A 4-team stage, 2 qualify; returns (stage, [A, B, C, D])."""
    stage, _ = make_soccer_stage(stage_type or "round_robin", **config)
    feed_cut(stage, 2)
    teams = [TeamFactory(league=stage.league, name=name) for name in "ABCD"]
    for team in teams:
        StageEntryFactory(stage=stage, team=team)
    return stage, teams


PAIRS = [(0, 1), (0, 2), (0, 3), (1, 2), (1, 3), (2, 3)]


def _play(stage, teams, results, **kwargs):
    for (i, j), (hg, ag) in results.items():
        report_match(
            MatchFactory(stage=stage, home_team=teams[i], away_team=teams[j], **kwargs), hg, ag
        )


def facet_last_round_near_the_cut_is_important():
    stage, t = _table()
    # A beat B and C, B beat D, C beat D: A 6, B 3, C 3, D 0; A-D and B-C are left.
    _play(stage, t, {(0, 1): (1, 0), (0, 2): (1, 0), (1, 3): (1, 0), (2, 3): (1, 0)})
    left = [MatchFactory(stage=stage, home_team=t[0], away_team=t[3])]
    left.append(MatchFactory(stage=stage, home_team=t[1], away_team=t[2]))
    ctx = ImportanceContext()
    a_d, b_c = (match_importance(m, ctx) for m in left)
    assert a_d.value == b_c.value == DECISIVE_SCORE
    assert a_d.important and "can decide who qualifies" in a_d.why


def facet_the_last_round_of_a_group_is_judged_by_the_places_the_group_fills():
    """A10: two groups of four, the first four go through, so two of each group."""
    stage, _ = make_soccer_stage("round_robin")
    feed_cut(stage, 4)
    groups = {}
    for group in (1, 2):
        t = groups[group] = [TeamFactory(league=stage.league) for _ in range(4)]
        for team in t:
            StageEntryFactory(stage=stage, team=team, group=group)
        # A 6, B 3, C 3, D 0; A-D and B-C are left.
        results = {(0, 1): (1, 0), (0, 2): (1, 0), (1, 3): (1, 0), (2, 3): (1, 0)}
        _play(stage, t, results, group=group)
    t = groups[1]
    second_third = MatchFactory(stage=stage, group=1, home_team=t[1], away_team=t[2])
    MatchFactory(stage=stage, group=1, home_team=t[0], away_team=t[3])
    assert match_importance(second_third).value == DECISIVE_SCORE
    # The rest options count from the same line: third of the group's four, one place below it.
    assert _standing_lookup(stage)[t[2].pk] == (3, 4, 1)


def facet_last_round_after_the_teams_are_settled_is_not_important():
    stage, t = _table()
    # A and B beat C and D: A 6, B 6, C 0, D 0; A-B and C-D are left. A and B are in
    # (only the other can reach 6... 9), C and D are out (3 at most, two teams above).
    _play(stage, t, {(0, 2): (1, 0), (0, 3): (1, 0), (1, 2): (1, 0), (1, 3): (1, 0)})
    left = [MatchFactory(stage=stage, home_team=t[0], away_team=t[1])]
    left.append(MatchFactory(stage=stage, home_team=t[2], away_team=t[3]))
    ctx = ImportanceContext()
    a_b, c_d = (match_importance(m, ctx) for m in left)
    assert (a_b.value, c_d.value) == (0.2, 0.2)
    assert not a_b.important and not c_d.important


def facet_an_early_round_is_not_important():
    stage, t = _table()
    games = [MatchFactory(stage=stage, home_team=t[i], away_team=t[j]) for i, j in PAIRS]
    ctx = ImportanceContext()
    assert [match_importance(m, ctx).value for m in games] == [0.2] * 6
    assert not any(match_importance(m, ctx).important for m in games)


def facet_swiss_last_round_and_pending_last_round():
    stage, t = _table(STAGE_TYPE_SWISS, swiss_rounds=3)
    r1, r2 = StageRoundFactory(stage=stage, index=1), StageRoundFactory(stage=stage, index=2)
    _play(stage, t, {(0, 1): (1, 0), (2, 3): (1, 0)}, stage_round=r1)
    _play(stage, t, {(0, 2): (1, 0), (1, 3): (1, 0)}, stage_round=r2)  # A 6, B 3, C 3, D 0
    r3 = StageRoundFactory(stage=stage, index=3)
    drawn = MatchFactory(stage=stage, stage_round=r3, home_team=t[0], away_team=t[3])
    MatchFactory(stage=stage, stage_round=r3, home_team=t[1], away_team=t[2])
    pending = MatchFactory(stage=stage, stage_round=r3, home_team=None, away_team=None)
    ctx = ImportanceContext()
    assert match_importance(drawn, ctx).important
    assert match_importance(pending, ctx).value == DECISIVE_SCORE
    assert "Swiss round 3 of 3" in match_importance(drawn, ctx).why


def facet_swiss_early_round_is_not_important():
    stage, t = _table(STAGE_TYPE_SWISS, swiss_rounds=3)
    r1 = StageRoundFactory(stage=stage, index=1)
    first = MatchFactory(stage=stage, stage_round=r1, home_team=t[0], away_team=t[1])
    MatchFactory(stage=stage, stage_round=r1, home_team=t[2], away_team=t[3])
    importance = match_importance(first)
    assert not importance.important
    assert importance.value == pytest.approx(0.3 + 0.1 / 3, abs=1e-3)


def facet_a_hand_set_value_wins_both_ways():
    final = _knockout("F", importance_override=0.1)
    assert match_importance(final).value == 0.1 and not match_importance(final).important
    assert match_importance(final).manual
    stage, t = _table()
    plain = MatchFactory(stage=stage, home_team=t[0], away_team=t[1], importance_override=0.9)
    assert match_importance(plain).important and match_importance(plain).why == "set by hand"


def facet_tier_order_is_final_semi_decisive_swiss_group():
    stage = make_soccer_stage(STAGE_TYPE_SINGLE_ELIM)[0]
    final = match_importance(_knockout("F", stage)).value
    semi = match_importance(_knockout("SF2", stage)).value
    swiss_late = match_importance(_swiss(4, home_team=None, away_team=None)).value
    swiss_early = match_importance(_swiss(1, home_team=None, away_team=None)).value
    group = match_importance(MatchFactory(stage=make_soccer_stage()[0])).value
    assert final > semi > DECISIVE_SCORE > swiss_late > swiss_early > group


def facet_many_matches_cost_the_same_queries_as_a_few():
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    stage, t = _table()
    _play(stage, t, {(0, 1): (1, 0), (0, 2): (1, 0), (1, 3): (1, 0), (2, 3): (1, 0)})
    few = [MatchFactory(stage=stage, home_team=t[0], away_team=t[3])]
    many = few + [MatchFactory(stage=stage, home_team=t[1], away_team=t[2]) for _ in range(8)]

    def cost(matches):
        fresh = type(matches[0]).objects.filter(pk__in=[m.pk for m in matches])
        ctx = ImportanceContext()
        with CaptureQueriesContext(connection) as queries:
            for match in fresh.select_related("stage__league", "stage_round"):
                match_importance(match, ctx)
        return len(queries)

    assert cost(many) == cost(few)


@pytest.mark.django_db
def test_scenarios(request):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(request):  # knockout_tiers_by_round_and_all_important
        facet_knockout_tiers_by_round_and_all_important()
    with facet(request):  # a_team_that_has_clinched_is_not_flipped
        facet_a_team_that_has_clinched_is_not_flipped()
    with facet(request):  # a_team_that_is_eliminated_is_not_flipped
        facet_a_team_that_is_eliminated_is_not_flipped()
    with facet(request):  # the_cut_line_teams_are_flipped_in_the_last_round
        facet_the_cut_line_teams_are_flipped_in_the_last_round()
    with facet(request):  # an_early_round_cannot_flip_anyone
        facet_an_early_round_cannot_flip_anyone()
    with facet(request):  # a_match_decides_nothing_when_everybody_qualifies
        facet_a_match_decides_nothing_when_everybody_qualifies()
    with facet(request):  # last_round_near_the_cut_is_important
        facet_last_round_near_the_cut_is_important()
    with facet(request):  # the_last_round_of_a_group_is_judged_by_the_places_the_group_fills
        facet_the_last_round_of_a_group_is_judged_by_the_places_the_group_fills()
    with facet(request):  # last_round_after_the_teams_are_settled_is_not_important
        facet_last_round_after_the_teams_are_settled_is_not_important()
    with facet(request):  # an_early_round_is_not_important
        facet_an_early_round_is_not_important()
    with facet(request):  # swiss_last_round_and_pending_last_round
        facet_swiss_last_round_and_pending_last_round()
    with facet(request):  # swiss_early_round_is_not_important
        facet_swiss_early_round_is_not_important()
    with facet(request):  # a_hand_set_value_wins_both_ways
        facet_a_hand_set_value_wins_both_ways()
    with facet(request):  # tier_order_is_final_semi_decisive_swiss_group
        facet_tier_order_is_final_semi_decisive_swiss_group()
    with facet(request):  # many_matches_cost_the_same_queries_as_a_few
        facet_many_matches_cost_the_same_queries_as_a_few()
