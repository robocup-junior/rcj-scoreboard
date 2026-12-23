import datetime

import pytest
from django.utils import timezone

from core.models import Stage, StageEntry
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    StageRoundFactory,
    TeamFactory,
    UserFactory,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)
from soccer.results import standings
from soccer.services.auto_seed import AutoSeedError, auto_seed_from_source
from soccer.stages import run_state
from soccer.stages.run_state import IneligibilityReason as Reason
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory
from tests.audit_guard import unlogged_writes
from tests.facets import cases, facet, patched

pytestmark = pytest.mark.django_db
S = Match.Status


def _match(stage, kind="scheduled", *, home_goals=3, away_goals=0, **kwargs):
    """A match of ``kind``: a Match.Status value or ``"bye"``, with the fields its status needs."""
    if kind == "bye":
        return MatchFactory(stage=stage, is_bye=True, away_team=None, **kwargs)
    if kind in (S.COMPLETED, S.FORFEITED, S.WITHDRAWN_FORFEIT):
        kwargs.update(reported_by=UserFactory(), reported_at=timezone.now())
        kwargs.update(home_goals=home_goals, away_goals=away_goals)
    if kind in (S.FORFEITED, S.WITHDRAWN_FORFEIT):
        kwargs.update(home_points=stage.league.tournament.points_win, away_points=0)
    if kind == S.WITHDRAWN_FORFEIT:
        kwargs.update(home_goals=0, away_goals=0)
    return MatchFactory(stage=stage, status=kind, **kwargs)


def _played(stage, home, away, home_goals, away_goals, **kwargs):
    return _match(
        stage,
        S.COMPLETED,
        home_team=home,
        away_team=away,
        home_goals=home_goals,
        away_goals=away_goals,
        **kwargs,
    )


def facet_current_stage_for_league(stages, expected):
    league = LeagueFactory()
    created = []
    for order, (status, kinds) in enumerate(stages):
        stage = StageFactory(league=league, order=order, status=status)
        for kind in kinds:
            _match(stage, kind)
        created.append(stage)
    got = run_state.current_stage_for_league(league)
    assert got == (None if expected is None else created[expected])


def facet_match_counts(stage, kinds, total, byes, blocking):
    for kind in kinds:
        _match(stage, kind)
    rs = run_state.get_stage_run_state(stage)
    assert (rs.total, rs.bye_count, rs.blocking_count) == (total, byes, blocking)
    assert rs.is_complete is (blocking == 0)
    expected_by_status = {}
    for kind in kinds:
        if kind != "bye":
            expected_by_status[kind] = expected_by_status.get(kind, 0) + 1
    assert rs.by_status == expected_by_status


def _entered(stage, n, **entry_kwargs):
    teams = [TeamFactory(league=stage.league) for _ in range(n)]
    for team in teams:
        StageEntryFactory(stage=stage, team=team, **entry_kwargs)
    return teams


def facet_round_robin_multi_group_standings():
    stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
    for group in (1, 2):
        home, away = _entered(stage, 2, group=group)
        _played(stage, home, away, 2, 0, group=group)
    rs = run_state.get_stage_run_state(stage)
    assert sorted(rs.standings_by_group) == [1, 2]
    assert all(len(rows) == 2 for rows in rs.standings_by_group.values())
    assert len(rs.standings_overall) == 4


def facet_swiss_standings_never_grouped(group):
    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    t1, t2 = _entered(stage, 2, group=group)
    _played(stage, t1, t2, 1, 0, stage_round=StageRoundFactory(stage=stage, index=1))
    rs = run_state.get_stage_run_state(stage)
    assert len(rs.standings_overall) == 2
    assert rs.standings_by_group == {}


def _complete_rr_source(source, n_teams=4):
    """Full round robin where earlier teams beat later ones, so ranks follow creation order."""
    teams = _entered(source, n_teams)
    for i, home in enumerate(teams):
        for j in range(i + 1, n_teams):
            _played(source, home, teams[j], n_teams - i, j)
    return teams


def _se_target(source, *, order=1, bracket_size=4, seed_from=None):
    target = StageFactory(league=source.league, order=order, stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(
        stage=target,
        se_bracket_size=bracket_size,
        seed_source_stage=seed_from or source,
    )
    return target


def _ready_target(source, **kwargs):
    _complete_rr_source(source)
    return _se_target(source, **kwargs)


def _scramble_ranks(monkeypatch):
    original = standings.compute

    def reversed_ranks(stage, group=None):
        rows = original(stage, group=group)
        for i, row in enumerate(reversed(rows), start=1):
            row.rank = i
        return rows

    monkeypatch.setattr(standings, "compute", reversed_ranks)


def _gate_no_next_stage(source, monkeypatch):
    return None


def _gate_no_config(source, monkeypatch):
    return StageFactory(league=source.league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)


def _gate_no_seed_source(source, monkeypatch):
    target = _gate_no_config(source, monkeypatch)
    SoccerStageConfigFactory(stage=target, se_bracket_size=4)
    return target


def _gate_other_seed_source(source, monkeypatch):
    other = StageFactory(league=source.league, order=1, stage_type=STAGE_TYPE_ROUND_ROBIN)
    with unlogged_writes("test data: the stage order"):
        Stage.objects.filter(pk=source.pk).update(order=2)
    source.refresh_from_db()
    return _se_target(source, order=3, seed_from=other)


def _gate_target_has_matches(source, monkeypatch):
    target = _ready_target(source)
    _match(target)
    return target


def _gate_pipeline_entries(source, monkeypatch):
    target = _ready_target(source)
    StageEntryFactory(stage=target, status=StageEntry.Status.ADVANCED)
    return target


def _gate_frozen(source, monkeypatch):
    target = _ready_target(source)
    entry = StageEntryFactory(stage=target)
    # After creation, so the frozen_at >= entered_at constraint can't race auto_now_add.
    entry.frozen_at = timezone.now() + datetime.timedelta(seconds=1)
    entry.save(update_fields=["frozen_at"])
    return target


def _gate_source_incomplete(source, monkeypatch):
    target = _ready_target(source)
    _match(source)
    return target


def _gate_unordered(source, monkeypatch):
    _scramble_ranks(monkeypatch)
    return _ready_target(source)


def _gate_unordered_and_short(source, monkeypatch):
    _scramble_ranks(monkeypatch)
    return _ready_target(source, bracket_size=8)


def facet_ineligible_reason_matches_auto_seed_refusal(gate, reason, monkeypatch):
    source = StageFactory(league=LeagueFactory(), order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
    target = gate(source, monkeypatch)
    rs = run_state.get_stage_run_state(source)
    assert rs.next_stage == target
    assert rs.next_stage_eligible is False
    assert rs.ineligibility_reason == reason
    if target is not None:
        with pytest.raises(AutoSeedError):
            auto_seed_from_source(target)


def facet_under_supply_never_blocks_and_carries_a_hint():
    source = StageFactory(league=LeagueFactory(), order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
    target = _ready_target(source, bracket_size=8)
    rs = run_state.get_stage_run_state(source)
    assert (rs.next_stage, rs.next_stage_eligible, rs.ineligibility_reason) == (target, True, None)
    assert rs.fewer_qualify == "Fewer qualify than planned: 4 of 8."
    assert len(auto_seed_from_source(target).entries) == 4


def facet_a_full_supply_has_no_hint():
    source = StageFactory(league=LeagueFactory(), order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
    _ready_target(source)
    assert run_state.get_stage_run_state(source).fewer_qualify == ""


def facet_eligible_source_is_accepted_by_auto_seed():
    source = StageFactory(league=LeagueFactory(), order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
    target = _ready_target(source)
    rs = run_state.get_stage_run_state(source)
    assert (rs.next_stage, rs.next_stage_eligible, rs.ineligibility_reason) == (target, True, None)
    result = auto_seed_from_source(target)
    assert [e.seed for e in result.entries] == [1, 2, 3, 4]
    assert result.tied_at_cut == []


def facet_swiss_and_round_robin_targets_take_every_source_team(stage_type, config):
    source = StageFactory(league=LeagueFactory(), order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
    _complete_rr_source(source)
    target = StageFactory(league=source.league, order=1, stage_type=stage_type)
    SoccerStageConfigFactory(stage=target, seed_source_stage=source, **config)
    rs = run_state.get_stage_run_state(source)
    assert (rs.next_stage_eligible, rs.ineligibility_reason) == (True, None)
    assert rs.cut.capacity == 4 and not rs.cut.nonqualifying_team_ids
    assert [e.seed for e in auto_seed_from_source(target).entries] == [1, 2, 3, 4]


def facet_single_elim_source_keeps_parity():
    league = LeagueFactory()
    source = StageFactory(league=league, order=0, stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(stage=source, se_bracket_size=4)
    teams = [TeamFactory(league=league) for _ in range(4)]
    for seed, team in enumerate(teams, start=1):
        StageEntryFactory(stage=source, team=team, seed=seed)
    _played(source, teams[0], teams[1], 2, 1)
    _played(source, teams[2], teams[3], 1, 0)
    target = _se_target(source)
    if run_state.get_stage_run_state(source).next_stage_eligible:
        assert len(auto_seed_from_source(target).entries) == 4
    else:
        with pytest.raises(AutoSeedError):
            auto_seed_from_source(target)


def facet_cut_splits_standings_at_bracket_size(n_teams, bracket_size, qualifying, nonqualifying):
    source = StageFactory(league=LeagueFactory(), order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
    _complete_rr_source(source, n_teams)
    _se_target(source, bracket_size=bracket_size)
    rs = run_state.get_stage_run_state(source)
    ranked = tuple(r.team.id for r in rs.standings_overall)
    assert rs.cut == run_state.CutInfo(
        capacity=bracket_size,
        qualifying_team_ids=ranked[:qualifying],
        nonqualifying_team_ids=ranked[qualifying:],
        tied_team_ids=(),
        tie_at_cut=False,
    )
    assert len(rs.cut.nonqualifying_team_ids) == nonqualifying
    # A short supply still projects a cut and never blocks; it carries a hint.
    assert rs.next_stage_eligible is True
    assert (rs.fewer_qualify == "") is (n_teams >= bracket_size)


def facet_cut_is_none_without_a_seed_linked_se_target(gate, monkeypatch):
    source = StageFactory(league=LeagueFactory(), order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
    gate(source, monkeypatch)
    assert run_state.get_stage_run_state(source).cut is None


def facet_tie_at_cut_reported_when_fallback_separates_teams():
    source = StageFactory(league=LeagueFactory(), order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
    t0, t1, t2, t3 = _entered(source, 4)
    for home, away, hg, ag in [
        (t0, t1, 3, 0),
        (t0, t2, 3, 0),
        (t0, t3, 3, 0),
        (t1, t3, 2, 0),
        (t2, t3, 2, 0),
        (t1, t2, 1, 1),
    ]:
        _played(source, home, away, hg, ag)
    _se_target(source, bracket_size=2)
    rs = run_state.get_stage_run_state(source)
    assert (
        rs.standings_overall[1].resolved_by_fallback or rs.standings_overall[2].resolved_by_fallback
    )
    assert rs.cut.tie_at_cut is True
    assert set(rs.cut.tied_team_ids) == {t1.id, t2.id}


def facet_only_single_elim_stages_carry_a_final_ranking():
    from soccer.tests.factories import make_soccer_stage

    knockout, _ = make_soccer_stage("single_elim", entries=2, se_bracket_size=2)
    league_table, _ = make_soccer_stage("round_robin", entries=2, rr_legs=1)
    assert run_state.get_stage_run_state(knockout).final_ranking is not None
    assert run_state.get_stage_run_state(knockout).standings_overall == []
    assert run_state.get_stage_run_state(league_table).final_ranking is None


@pytest.mark.django_db
def test_scenarios_part_1(request):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once. (Part 1 of 3.)"""
    for p0 in cases(
        "gate, reason",
        [
            (_gate_no_next_stage, Reason.NO_NEXT_STAGE),
            (_gate_no_config, Reason.TARGET_NO_CONFIG),
            (_gate_no_seed_source, Reason.TARGET_NO_SEED_SOURCE),
            (_gate_other_seed_source, Reason.TARGET_SEED_SOURCE_OTHER_STAGE),
            (_gate_target_has_matches, Reason.TARGET_HAS_MATCHES),
            (_gate_pipeline_entries, Reason.TARGET_HAS_PIPELINE_ENTRIES),
            (_gate_frozen, Reason.TARGET_FROZEN),
            (_gate_source_incomplete, Reason.SOURCE_INCOMPLETE),
            (_gate_unordered, Reason.SOURCE_STANDINGS_UNORDERED),
            (_gate_unordered_and_short, Reason.SOURCE_STANDINGS_UNORDERED),
        ],
    ):
        with (
            facet(request),
            patched() as p,
        ):  # ineligible_reason_matches_auto_seed_refusal
            facet_ineligible_reason_matches_auto_seed_refusal(monkeypatch=p.monkeypatch, **p0)


@pytest.mark.sweep
@pytest.mark.django_db
def test_scenarios_part_2(request):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once. (Part 2 of 3.)"""
    for p0 in cases("kinds, total, byes, blocking", [(["bye"], 0, 1, 0)]):
        with facet(request) as get:  # match_counts
            facet_match_counts(stage=get("stage"), **p0)
    with facet(request) as get:  # under_supply_never_blocks_and_carries_a_hint
        facet_under_supply_never_blocks_and_carries_a_hint()
    for p0 in cases(
        ("stage_type", "config"), [("swiss", {"swiss_rounds": 2}), ("round_robin", {"rr_legs": 1})]
    ):
        with facet(request) as get:  # swiss_and_round_robin_targets_take_every_source_team
            facet_swiss_and_round_robin_targets_take_every_source_team(**p0)
    with facet(request) as get:  # single_elim_source_keeps_parity
        facet_single_elim_source_keeps_parity()
    for p0 in cases(
        "n_teams, bracket_size, qualifying, nonqualifying", [(4, 4, 4, 0), (3, 8, 3, 0)]
    ):
        with facet(request) as get:  # cut_splits_standings_at_bracket_size
            facet_cut_splits_standings_at_bracket_size(**p0)
    with facet(request) as get:  # tie_at_cut_reported_when_fallback_separates_teams
        facet_tie_at_cut_reported_when_fallback_separates_teams()


@pytest.mark.sweep
@pytest.mark.django_db
def test_scenarios_part_3(request):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once. (Part 3 of 3.)"""
    for p0 in cases(
        "stages, expected",
        [
            ([(Stage.Status.OPEN, [S.SCHEDULED]), (Stage.Status.OPEN, [S.SCHEDULED])], 0),
            ([(Stage.Status.COMPLETE, [S.COMPLETED]), (Stage.Status.COMPLETE, [S.COMPLETED])], 1),
            ([(Stage.Status.OPEN, [S.COMPLETED])], 0),
        ],
    ):
        with facet(request):  # current_stage_for_league
            facet_current_stage_for_league(**p0)
    with facet(request):  # round_robin_multi_group_standings
        facet_round_robin_multi_group_standings()
    for p0 in cases("group", [1]):
        with facet(request):  # swiss_standings_never_grouped
            facet_swiss_standings_never_grouped(**p0)
    with facet(request):  # a_full_supply_has_no_hint
        facet_a_full_supply_has_no_hint()
    with facet(request):  # eligible_source_is_accepted_by_auto_seed
        facet_eligible_source_is_accepted_by_auto_seed()
    for p0 in cases("gate", [_gate_no_config, _gate_other_seed_source]):
        with (
            facet(request),
            patched() as p,
        ):  # cut_is_none_without_a_seed_linked_se_target
            facet_cut_is_none_without_a_seed_linked_se_target(monkeypatch=p.monkeypatch, **p0)
    with facet(request):  # only_single_elim_stages_carry_a_final_ranking
        facet_only_single_elim_stages_carry_a_final_ranking()
