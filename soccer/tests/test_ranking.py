"""Final ranking of a knockout stage (#373, D-KO-2) and shared places (#432)."""

import pytest
from django.db import transaction

from core.models import StageEntry
from core.tests.factories import LeagueFactory, StageEntryFactory, StageFactory, TournamentFactory
from soccer.fixtures import (
    generate_round_robin,
    generate_single_elim,
    resolve_downstream_placeholders,
)
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, Match
from soccer.results.stage_ranking import final_ranking, stage_ranking
from soccer.tests.factories import SoccerStageConfigFactory, make_soccer_stage, report_match
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db
S = Match.Status


def _label(match):
    return match.code.partition(":")[2]


class Knockout:
    """A generated bracket whose teams are addressed by entry seed."""

    def __init__(self, stage, entries):
        self.stage = stage
        self.team = {e.seed: e.team for e in entries}
        self.seed = {e.team_id: e.seed for e in entries}

    def play(self, *, upsets=(), skip=(), **per_label):
        """Report every match in bracket order; the better seed wins unless the label is in
        ``upsets``. ``skip`` leaves labels scheduled; ``per_label`` maps a label to a status."""
        with transaction.atomic():
            for match in self.stage.matches.order_by("sequence"):
                label = _label(match)
                if label in skip:
                    continue
                match.refresh_from_db()
                home_wins = self.seed[match.home_team_id] < self.seed[match.away_team_id]
                if label in upsets:
                    home_wins = not home_wins
                goals = (1, 0) if home_wins else (0, 1)
                if label in per_label:
                    status = per_label[label]
                    if status == S.CANCELLED:
                        report_match(match, None, None, status=status)
                    else:
                        points = (3, 0) if home_wins else (0, 3)
                        goals = (0, 0) if status == S.WITHDRAWN_FORFEIT else (None, None)
                        report_match(
                            match,
                            *goals,
                            status=status,
                            home_points=points[0],
                            away_points=points[1],
                        )
                else:
                    report_match(match, *goals)
                if match.home_team_id and match.away_team_id:
                    resolve_downstream_placeholders(match)

    def ranking(self):
        return final_ranking(self.stage)

    def places(self):
        """``[(place, seed)]`` in listed order; seed is ``None`` for an outsider."""
        return [(r.place, self.seed.get(r.team.id)) for r in self.ranking().rows]


def knockout(size, *, teams=None, third=True, seeded=True, source=None, **config):
    stage, entries = make_soccer_stage(
        STAGE_TYPE_SINGLE_ELIM,
        entries=teams or size,
        se_bracket_size=size,
        third_place_match=third,
        seed_source_stage=source,
        **config,
    )
    if not seeded:
        StageEntry.objects.filter(stage=stage).update(seed=None)
        for entry in entries:
            entry.seed = None
    generate_single_elim(stage)
    return Knockout(stage, entries)


class TestBracketRanking:
    def test_four_teams_with_a_third_place_match(self):
        ko = knockout(4)
        ko.play(upsets={"SF2", "F"})  # 3 beats 2, then 3 beats 1; 2 wins the third-place match
        assert ko.ranking().complete
        assert ko.places() == [(1, 3), (2, 1), (3, 2), (4, 4)]
        assert [r.how for r in ko.ranking().rows] == [
            "Won the final",
            "Lost the final",
            "Won the third-place match",
            "Lost the third-place match",
        ]

    def test_semi_final_losers_without_a_third_place_match_follow_their_seed(self):
        ko = knockout(4, third=False)
        # The 2 seed lost to 3, the 4 seed to 1: seed order still puts 2 above 4.
        ko.play(upsets={"SF2"})
        assert ko.places() == [(1, 1), (2, 3), (3, 2), (4, 4)]
        rows = ko.ranking().rows
        assert rows[2].how == "Lost in the semi-finals · ranked by seed 2"
        assert rows[3].prior_rank == 4

    def test_eight_teams_rank_quarter_final_losers_fifth_to_eighth(self):
        ko = knockout(8)
        ko.play(upsets={"QF1", "QF4"})  # 8 beats 1, 6 beats 3
        assert ko.ranking().complete
        places = ko.places()
        assert [p for p, _ in places] == list(range(1, 9))
        # The four quarter-final losers, in seed order, whoever they lost to.
        assert places[4:] == [(5, 1), (6, 3), (7, 5), (8, 7)]

    def test_a_team_with_a_bye_ranks_by_the_round_it_lost_in(self):
        ko = knockout(8, teams=6, third=False)
        ko.play(upsets={"SF1"})  # seed 1 (a bye in round one) loses its first match
        assert ko.ranking().complete
        # Seed 1 lost a semi-final, so it sits above the quarter-final losers 5 and 6.
        assert ko.places() == [(1, 2), (2, 4), (3, 1), (4, 3), (5, 5), (6, 6)]

    def test_the_top_seed_can_lose_the_final(self):
        ko = knockout(4)
        ko.play(upsets={"F"})
        assert ko.places()[:2] == [(1, 2), (2, 1)]

    @pytest.mark.parametrize("status", [S.FORFEITED, S.WITHDRAWN_FORFEIT])
    def test_forfeit_winners_follow_the_points(self, status):
        ko = knockout(4)
        ko.play(F=status, upsets={"F"})
        assert ko.ranking().complete
        assert ko.places()[:2] == [(1, 2), (2, 1)]

    def test_a_cancelled_final_is_flagged_and_ordered_by_seed(self):
        ko = knockout(4)
        ko.play(F=S.CANCELLED)
        rows = ko.ranking().rows
        assert ko.ranking().complete
        assert [(r.place, r.decided_by_match) for r in rows[:2]] == [(1, False), (2, False)]
        assert [ko.seed[r.team.id] for r in rows[:2]] == [1, 2]
        assert "no winner recorded" in rows[0].how

    def test_an_unfinished_stage_has_no_places_for_teams_still_in(self):
        ko = knockout(4)
        ko.play(skip={"F", "3RD"})
        ranking = ko.ranking()
        assert not ranking.complete and ranking.has_results
        assert [r.place for r in ranking.rows] == [None, None, None, None]
        assert {r.how for r in ranking.rows} == {"Still playing"}

    def test_quarter_final_losers_are_placed_while_the_semi_finals_are_open(self):
        ko = knockout(8)
        ko.play(skip={"SF1", "SF2", "F", "3RD"})
        rows = ko.ranking().rows
        assert [r.place for r in rows] == [None] * 4 + [5, 6, 7, 8]

    def test_no_matches_gives_an_empty_ranking(self):
        stage, _ = make_soccer_stage(STAGE_TYPE_SINGLE_ELIM, entries=4, se_bracket_size=4)
        assert final_ranking(stage).rows == []

    def test_teams_that_cannot_be_separated_share_a_place(self):
        with unlogged_writes("test data: entries without a seed"):
            ko = knockout(8, seeded=False)
        # Home wins everywhere: no seed or source ranks the four quarter-final losers.
        with transaction.atomic():
            for match in ko.stage.matches.order_by("sequence"):
                match.refresh_from_db()
                report_match(match, 1, 0)
                resolve_downstream_placeholders(match)
        rows = ko.ranking().rows
        assert [r.place for r in rows] == [1, 2, 3, 4, 5, 5, 5, 5]
        assert all(r.shared for r in rows[4:]) and not any(r.shared for r in rows[:4])
        assert rows[4].prior_rank is None


def _ranked_round_robin(league, team_count):
    """A finished round-robin stage in which team ``i`` beats every team below it."""
    stage, entries = make_soccer_stage(
        STAGE_TYPE_ROUND_ROBIN, entries=team_count, league=league, rr_legs=1
    )
    rank = {e.team_id: e.seed for e in entries}
    generate_round_robin(stage)
    for match in stage.matches.filter(is_bye=False):
        home_better = rank[match.home_team_id] < rank[match.away_team_id]
        report_match(match, *((1, 0) if home_better else (0, 1)))
    return stage, entries


class TestSourceRanking:
    def _sourced(self, size=4, teams=6, **config):
        league = LeagueFactory(tournament=TournamentFactory())
        source, source_entries = _ranked_round_robin(league, teams)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM, name="Finals")
        SoccerStageConfigFactory(
            stage=stage, se_bracket_size=size, seed_source_stage=source, **config
        )
        entries = [
            StageEntryFactory(stage=stage, team=e.team, seed=e.seed) for e in source_entries[:size]
        ]
        generate_single_elim(stage)
        return Knockout(stage, entries), source_entries

    def test_teams_that_did_not_qualify_follow_in_source_order(self):
        ko, source_entries = self._sourced(third_place_match=False)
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

    def test_losers_are_ordered_by_the_source_ranking_not_the_entry_seed(self):
        ko, _source_entries = self._sourced(third_place_match=False)
        ko.play()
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

    def test_a_round_robin_source_uses_the_overall_rank(self):
        ko, source_entries = self._sourced(size=2, teams=3)
        ko.play()
        rows = ko.ranking().rows
        assert [r.team.id for r in rows] == [e.team_id for e in source_entries]
        assert rows[2].place == 3


def test_stage_ranking_shares_a_place_when_the_standings_cannot_separate_teams():
    league = LeagueFactory(tournament=TournamentFactory())
    stage, _entries = make_soccer_stage(STAGE_TYPE_ROUND_ROBIN, entries=3, league=league, rr_legs=1)
    generate_round_robin(stage)
    for match in stage.matches.filter(is_bye=False):
        report_match(match, 1, 1)  # every game drawn
    rows = stage_ranking(stage)
    assert [r.place for r in rows] == [1, 1, 1]
    assert all(r.shared for r in rows)


class TestPageAndFinalThirdRanking:
    def test_page_playoff_of_three_decides_first_to_third(self):
        ko = knockout(3, knockout_format="page_playoff", third=False)
        ko.play(upsets={"PO"})  # 3 beats 2, then loses to the top seed
        assert ko.ranking().complete
        assert ko.places() == [(1, 1), (2, 3), (3, 2)]
        assert [r.how for r in ko.ranking().rows] == [
            "Won the final",
            "Lost the final",
            "Lost in the play-off",
        ]

    def test_the_top_seed_can_still_lose_a_page_playoff_final(self):
        ko = knockout(3, knockout_format="page_playoff", third=False)
        ko.play(upsets={"F"})
        assert ko.places() == [(1, 2), (2, 1), (3, 3)]

    def test_page_playoff_of_four_adds_a_third_place_match(self):
        ko = knockout(4, knockout_format="page_playoff", third=True)
        ko.play(upsets={"F"})
        # 2 beat 3 in the play-off and then 1 in the final; 3 beat seed 4 for third.
        assert ko.places() == [(1, 2), (2, 1), (3, 3), (4, 4)]
        assert ko.ranking().rows[2].how == "Won the third-place match"

    def test_page_playoff_below_the_knockout_follows_the_source_ranking(self):
        ko = TestSourceRanking()._sourced(
            size=3, teams=5, knockout_format="page_playoff", third_place_match=False
        )[0]
        ko.play()
        places = [(r.place, r.how.split(" · ")[0]) for r in ko.ranking().rows]
        assert places == [
            (1, "Won the final"),
            (2, "Lost the final"),
            (3, "Lost in the play-off"),
            (4, "Did not qualify"),
            (5, "Did not qualify"),
        ]

    def test_the_playoff_stays_open_until_it_is_played(self):
        ko = knockout(4, knockout_format="page_playoff", third=True)
        ko.play(skip={"PO", "F", "3RD"})
        assert [r.place for r in ko.ranking().rows] == [None] * 4
        assert not ko.ranking().complete

    def test_final_and_third_place_mirrors_the_german_open_finals(self):
        # German Open 2026, 2vs2 finals: both away teams won (final 2:3, third place 9:17).
        ko = knockout(4, knockout_format="final_third", third=True)
        ko.play(upsets={"F", "3RD"})
        assert ko.ranking().complete
        assert ko.places() == [(1, 2), (2, 1), (3, 4), (4, 3)]

    def test_final_and_third_place_with_a_cancelled_third_place_match(self):
        ko = knockout(4, knockout_format="final_third", third=True)
        ko.play(**{"3RD": S.CANCELLED})
        rows = ko.ranking().rows
        assert [(r.place, r.decided_by_match) for r in rows] == [
            (1, True),
            (2, True),
            (3, False),
            (4, False),
        ]
        assert [ko.seed[r.team.id] for r in rows[2:]] == [3, 4]


class TestSingleRoundRanking:
    """A stage that plays one round: winners above losers, each half in the prior order (P-S2b)."""

    def _semis(self, **kw):
        return knockout(4, third=False, knockout_format="single_round", **kw)

    def test_winners_rank_above_losers_whatever_the_seed(self):
        ko = self._semis()
        ko.play(upsets={"SF1", "SF2"})  # 4 beats 1, 3 beats 2
        assert ko.ranking().complete
        # Winners 3 and 4 first (seed order), then the losers 1 and 2 (seed order).
        assert ko.places() == [(1, 3), (2, 4), (3, 1), (4, 2)]
        assert [r.how.split(" ·")[0] for r in ko.ranking().rows] == [
            "Won the semi-finals",
            "Won the semi-finals",
            "Lost in the semi-finals",
            "Lost in the semi-finals",
        ]

    def test_losers_follow_the_earlier_stages_order_with_distinct_places(self):
        ko = self._semis()
        ko.play(upsets={"SF2"})  # 3 beats 2: winners 1 and 3, losers 2 and 4
        rows = ko.ranking().rows
        assert ko.places() == [(1, 1), (2, 3), (3, 2), (4, 4)]
        assert not any(r.shared for r in rows)
        assert rows[2].how == "Lost in the semi-finals · ranked by seed 2"

    def test_losers_that_the_earlier_stage_could_not_separate_share_a_place(self):
        with unlogged_writes("test data: entries without a seed"):
            ko = self._semis(seeded=False)
        for match in ko.stage.matches.order_by("sequence"):
            report_match(match, 1, 0)  # the home side wins both
        rows = ko.ranking().rows
        assert [r.place for r in rows] == [1, 1, 3, 3]
        assert all(r.shared for r in rows)

    def test_the_stage_is_open_until_both_matches_are_played(self):
        ko = self._semis()
        ko.play(skip={"SF2"})
        rows = ko.ranking().rows
        assert not ko.ranking().complete
        # The two teams still playing are listed first; SF1's winner and loser follow.
        assert [r.place for r in rows] == [None, None, 3, 4]
        assert [ko.seed[r.team.id] for r in rows[2:]] == [1, 4]

    def test_a_final_without_the_tick_after_the_semis_keeps_the_losers_in_seed_order(self):
        semis = self._semis()
        semis.play(upsets={"SF2"})  # winners 1 and 3, losers 2 and 4
        final = StageFactory(
            league=semis.stage.league,
            stage_type=STAGE_TYPE_SINGLE_ELIM,
            order=semis.stage.order + 1,
        )
        SoccerStageConfigFactory(
            stage=final,
            se_bracket_size=2,
            third_place_match=False,
            seed_source_stage=semis.stage,
            takes_from_place=1,
            takes_to_place=2,
        )
        from soccer.services.auto_seed import auto_seed_from_source

        auto_seed_from_source(final)
        generate_single_elim(final)
        for match in final.matches.all():
            report_match(match, 1, 0)
        rows = final_ranking(final).rows
        assert [semis.seed[r.team.id] for r in rows] == [1, 3, 2, 4]
        assert [r.place for r in rows] == [1, 2, 3, 4]
        assert not any(r.shared for r in rows)
