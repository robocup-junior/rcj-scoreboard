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
from soccer import run_state, standings
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)
from soccer.run_state import IneligibilityReason as Reason
from soccer.services.auto_seed import AutoSeedError, auto_seed_from_source
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory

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


@pytest.mark.parametrize(
    "stages, expected",
    [
        ([], None),
        ([(Stage.Status.DRAFT, []), (Stage.Status.DRAFT, [])], None),
        ([(Stage.Status.OPEN, ["bye"])], None),
        (
            [
                (Stage.Status.COMPLETE, [S.COMPLETED]),
                (Stage.Status.OPEN, [S.SCHEDULED]),
                (Stage.Status.DRAFT, []),
            ],
            1,
        ),
        ([(Stage.Status.OPEN, [S.SCHEDULED]), (Stage.Status.OPEN, [S.SCHEDULED])], 0),
        ([(Stage.Status.COMPLETE, [S.SCHEDULED])], 0),
        ([(Stage.Status.COMPLETE, [S.COMPLETED]), (Stage.Status.COMPLETE, [S.COMPLETED])], 1),
        ([(Stage.Status.OPEN, [S.COMPLETED])], 0),
    ],
)
def test_current_stage_for_league(stages, expected):
    league = LeagueFactory()
    created = []
    for order, (status, kinds) in enumerate(stages):
        stage = StageFactory(league=league, order=order, status=status)
        for kind in kinds:
            _match(stage, kind)
        created.append(stage)
    got = run_state.current_stage_for_league(league)
    assert got == (None if expected is None else created[expected])


def test_current_stage_ignores_other_leagues():
    live = StageFactory()
    _match(live)
    assert run_state.current_stage_for_league(LeagueFactory()) is None
    assert run_state.current_stage_for_league(live.league) == live


@pytest.mark.parametrize(
    "kinds, total, byes, blocking",
    [
        ([], 0, 0, 0),
        ([S.SCHEDULED] * 3, 3, 0, 3),
        ([S.COMPLETED, S.FORFEITED, S.WITHDRAWN_FORFEIT], 3, 0, 0),
        ([S.COMPLETED, S.CANCELLED], 2, 0, 0),
        (["bye", "bye", S.SCHEDULED], 1, 2, 1),
        (["bye"], 0, 1, 0),
        ([S.COMPLETED, S.CANCELLED, S.FORFEITED, S.SCHEDULED, S.SCHEDULED], 5, 0, 2),
    ],
)
def test_match_counts(stage, kinds, total, byes, blocking):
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


def test_round_robin_single_group_standings():
    stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
    t1, t2, t3 = _entered(stage, 3)
    _played(stage, t1, t2, 2, 0)
    _played(stage, t1, t3, 2, 0)
    _played(stage, t2, t3, 1, 1)
    rs = run_state.get_stage_run_state(stage)
    assert rs.standings_overall[0].team == t1
    assert len(rs.standings_overall) == 3
    assert rs.standings_by_group == {}


def test_round_robin_multi_group_standings():
    stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
    for group in (1, 2):
        home, away = _entered(stage, 2, group=group)
        _played(stage, home, away, 2, 0, group=group)
    rs = run_state.get_stage_run_state(stage)
    assert sorted(rs.standings_by_group) == [1, 2]
    assert all(len(rows) == 2 for rows in rs.standings_by_group.values())
    assert len(rs.standings_overall) == 4


@pytest.mark.parametrize("group", [None, 1])
def test_swiss_standings_never_grouped(group):
    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    t1, t2 = _entered(stage, 2, group=group)
    _played(stage, t1, t2, 1, 0, stage_round=StageRoundFactory(stage=stage, index=1))
    rs = run_state.get_stage_run_state(stage)
    assert len(rs.standings_overall) == 2
    assert rs.standings_by_group == {}


def test_single_elim_has_no_ui_standings():
    stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
    t1, t2 = _entered(stage, 2)
    _played(stage, t1, t2, 2, 1)
    rs = run_state.get_stage_run_state(stage)
    assert (rs.standings_overall, rs.standings_by_group) == ([], {})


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


def _gate_target_not_se(source, monkeypatch):
    return StageFactory(league=source.league, order=1, stage_type=STAGE_TYPE_ROUND_ROBIN)


def _gate_no_config(source, monkeypatch):
    return StageFactory(league=source.league, order=1, stage_type=STAGE_TYPE_SINGLE_ELIM)


def _gate_no_seed_source(source, monkeypatch):
    target = _gate_no_config(source, monkeypatch)
    SoccerStageConfigFactory(stage=target, se_bracket_size=4)
    return target


def _gate_other_seed_source(source, monkeypatch):
    other = StageFactory(league=source.league, order=1, stage_type=STAGE_TYPE_ROUND_ROBIN)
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


def _gate_under_supply(source, monkeypatch):
    return _ready_target(source, bracket_size=8)


def _gate_unordered(source, monkeypatch):
    _scramble_ranks(monkeypatch)
    return _ready_target(source)


def _gate_unordered_and_short(source, monkeypatch):
    _scramble_ranks(monkeypatch)
    return _ready_target(source, bracket_size=8)


def test_every_reason_is_covered():
    # Two reasons are DB-unreachable (config constraint / same-league next stage).
    assert len(Reason) == 13


@pytest.mark.parametrize(
    "gate, reason",
    [
        (_gate_no_next_stage, Reason.NO_NEXT_STAGE),
        (_gate_target_not_se, Reason.TARGET_NOT_SINGLE_ELIM),
        (_gate_no_config, Reason.TARGET_NO_CONFIG),
        (_gate_no_seed_source, Reason.TARGET_NO_SEED_SOURCE),
        (_gate_other_seed_source, Reason.TARGET_SEED_SOURCE_OTHER_STAGE),
        (_gate_target_has_matches, Reason.TARGET_HAS_MATCHES),
        (_gate_pipeline_entries, Reason.TARGET_HAS_PIPELINE_ENTRIES),
        (_gate_frozen, Reason.TARGET_FROZEN),
        (_gate_source_incomplete, Reason.SOURCE_INCOMPLETE),
        (_gate_under_supply, Reason.UNDER_SUPPLY),
        (_gate_unordered, Reason.SOURCE_STANDINGS_UNORDERED),
        (_gate_unordered_and_short, Reason.SOURCE_STANDINGS_UNORDERED),
    ],
)
def test_ineligible_reason_matches_auto_seed_refusal(gate, reason, monkeypatch):
    source = StageFactory(league=LeagueFactory(), order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
    target = gate(source, monkeypatch)
    rs = run_state.get_stage_run_state(source)
    assert rs.next_stage == target
    assert rs.next_stage_eligible is False
    assert rs.ineligibility_reason == reason
    if target is not None:
        with pytest.raises(AutoSeedError):
            auto_seed_from_source(target)


def test_eligible_source_is_accepted_by_auto_seed():
    source = StageFactory(league=LeagueFactory(), order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
    target = _ready_target(source)
    rs = run_state.get_stage_run_state(source)
    assert (rs.next_stage, rs.next_stage_eligible, rs.ineligibility_reason) == (target, True, None)
    result = auto_seed_from_source(target)
    assert [e.seed for e in result.entries] == [1, 2, 3, 4]
    assert result.tied_at_cut == []


def test_single_elim_source_keeps_parity():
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


@pytest.mark.parametrize(
    "n_teams, bracket_size, qualifying, nonqualifying",
    [(4, 4, 4, 0), (4, 2, 2, 2), (3, 8, 3, 0)],
)
def test_cut_splits_standings_at_bracket_size(n_teams, bracket_size, qualifying, nonqualifying):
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
    # A short supply still projects a cut, while staying ineligible.
    assert rs.next_stage_eligible is (n_teams >= bracket_size)


@pytest.mark.parametrize(
    "gate",
    [_gate_no_next_stage, _gate_target_not_se, _gate_no_config, _gate_other_seed_source],
)
def test_cut_is_none_without_a_seed_linked_se_target(gate, monkeypatch):
    source = StageFactory(league=LeagueFactory(), order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
    gate(source, monkeypatch)
    assert run_state.get_stage_run_state(source).cut is None


def test_tie_at_cut_reported_when_fallback_separates_teams():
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
