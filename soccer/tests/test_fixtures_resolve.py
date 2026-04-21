"""Tests for the placeholder resolution service (#24)."""

import datetime
import threading

import pytest
from django.db import connection, transaction

from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.fixtures import (
    FixtureGenerationError,
    generate_single_elim,
    resolve_downstream_placeholders,
)
from soccer.fixtures.resolve import _winner_loser
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory


def _make_match_raw(
    status,
    *,
    home_goals=None,
    away_goals=None,
    home_points=None,
    away_points=None,
    is_bye=False,
    stage=None,
):
    """Build a Match in the requested terminal shape BYPASSING save()
    validation. Used for unit tests of helpers that need to see
    shapes that Match._validation_errors would reject. For the
    validated completion path use ``_complete``."""
    stage = stage or StageFactory()
    match = MatchFactory(stage=stage)
    if is_bye:
        match.is_bye = True
        match.away_team = None
        match.home_goals = 10
        match.away_goals = 0
        match.status = Match.Status.COMPLETED
        match.save()
        return match
    if status == Match.Status.SCHEDULED:
        return match
    Match.objects.filter(pk=match.pk).update(
        status=status,
        home_goals=home_goals,
        away_goals=away_goals,
        home_points=home_points,
        away_points=away_points,
    )
    match.refresh_from_db()
    return match


class TestResolverPublicSurface:
    def test_importable_from_soccer_fixtures(self):
        from soccer.fixtures import resolve_downstream_placeholders  # noqa: F401

    def test_is_callable(self):
        from soccer.fixtures import resolve_downstream_placeholders

        assert callable(resolve_downstream_placeholders)


@pytest.mark.django_db
class TestGrammarPin:
    """Round-2 review: the resolver's _WINNER_PREFIX / _RUNNERUP_PREFIX
    constants duplicate the literals inside single_elim.py. If one
    side drifts silently, the resolver no-ops on every generated
    row. Pin the invariant end-to-end by generating a real bracket
    and verifying placeholder shape."""

    def test_generator_emits_resolvable_placeholders(self):
        from soccer.fixtures.resolve import _RUNNERUP_PREFIX, _WINNER_PREFIX

        tournament = TournamentFactory(has_third_place_match=True)
        league = LeagueFactory(tournament=tournament)
        stage = StageFactory(league=league, stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        for seed in range(1, 5):
            StageEntryFactory(stage=stage, seed=seed)
        matches = generate_single_elim(stage)

        by_label = {m.code.rsplit(":", 1)[-1]: m for m in matches}
        final = by_label["F"]
        third = by_label["3RD"]

        assert final.home_placeholder.startswith(_WINNER_PREFIX)
        assert final.away_placeholder.startswith(_WINNER_PREFIX)
        assert third.home_placeholder.startswith(_RUNNERUP_PREFIX)
        assert third.away_placeholder.startswith(_RUNNERUP_PREFIX)


@pytest.mark.django_db
class TestWinnerLoser:
    """Pure helper; see spec §9.1 table."""

    def test_scheduled_returns_none_none(self):
        m = _make_match_raw(Match.Status.SCHEDULED)
        assert _winner_loser(m) == (None, None)

    def test_cancelled_returns_none_none(self):
        m = _make_match_raw(Match.Status.CANCELLED)
        assert _winner_loser(m) == (None, None)

    def test_completed_home_wins(self):
        m = _make_match_raw(
            Match.Status.COMPLETED,
            home_goals=3,
            away_goals=1,
            home_points=3,
            away_points=0,
        )
        winner, loser = _winner_loser(m)
        assert (winner, loser) == (m.home_team, m.away_team)

    def test_completed_away_wins(self):
        m = _make_match_raw(
            Match.Status.COMPLETED,
            home_goals=1,
            away_goals=3,
            home_points=0,
            away_points=3,
        )
        winner, loser = _winner_loser(m)
        assert (winner, loser) == (m.away_team, m.home_team)

    def test_completed_draw_returns_none_none_defensively(self):
        m = _make_match_raw(
            Match.Status.COMPLETED,
            home_goals=2,
            away_goals=2,
            home_points=1,
            away_points=1,
        )
        assert _winner_loser(m) == (None, None)

    def test_forfeited_home_awarded(self):
        m = _make_match_raw(
            Match.Status.FORFEITED,
            home_goals=None,
            away_goals=None,
            home_points=3,
            away_points=0,
        )
        winner, loser = _winner_loser(m)
        assert (winner, loser) == (m.home_team, m.away_team)

    def test_forfeited_away_awarded(self):
        m = _make_match_raw(
            Match.Status.FORFEITED,
            home_goals=None,
            away_goals=None,
            home_points=0,
            away_points=3,
        )
        winner, loser = _winner_loser(m)
        assert (winner, loser) == (m.away_team, m.home_team)

    def test_withdrawn_forfeit_home_present(self):
        m = _make_match_raw(
            Match.Status.WITHDRAWN_FORFEIT,
            home_goals=0,
            away_goals=0,
            home_points=3,
            away_points=0,
        )
        winner, loser = _winner_loser(m)
        assert (winner, loser) == (m.home_team, m.away_team)

    def test_completed_with_null_goals_returns_none_none(self):
        """Defensive branch: a bulk-update path could skip the
        completed-goals-required invariant and land here. Helper
        returns (None, None) rather than crashing on the None > None
        comparison."""
        m = _make_match_raw(
            Match.Status.COMPLETED,
            home_goals=None,
            away_goals=None,
            home_points=None,
            away_points=None,
        )
        assert _winner_loser(m) == (None, None)

    def test_forfeited_tied_points_returns_none_none(self):
        """Defensive branch: validated forfeit rows cannot have
        equal points, but a bulk-update path could. Helper returns
        (None, None) rather than silently awarding a side."""
        m = _make_match_raw(
            Match.Status.FORFEITED,
            home_goals=None,
            away_goals=None,
            home_points=0,
            away_points=0,
        )
        assert _winner_loser(m) == (None, None)

    def test_bye_returns_home_and_none(self):
        m = _make_match_raw(None, is_bye=True)
        winner, loser = _winner_loser(m)
        assert (winner, loser) == (m.home_team, None)


def _se_stage(bracket_size, team_count, *, has_third_place_match=True):
    """Set up a fresh SE stage with ``team_count`` active entries,
    bracket size ``bracket_size``, and generate fixtures. Returns
    ``(stage, matches_by_label)`` where label is the string after
    the final ``:`` in ``match.code`` (e.g. ``"SF1"``, ``"F"``,
    ``"3RD"``)."""
    tournament = TournamentFactory(has_third_place_match=has_third_place_match)
    league = LeagueFactory(tournament=tournament)
    stage = StageFactory(
        league=league,
        stage_type=STAGE_TYPE_SINGLE_ELIM,
    )
    SoccerStageConfigFactory(stage=stage, se_bracket_size=bracket_size)
    for seed in range(1, team_count + 1):
        StageEntryFactory(stage=stage, seed=seed)
    matches = generate_single_elim(stage)
    return stage, {m.code.rsplit(":", 1)[-1]: m for m in matches}


def _complete(match, home_goals, away_goals, user):
    """Drive a match to completed with the given goals."""
    match.home_goals = home_goals
    match.away_goals = away_goals
    match.status = Match.Status.COMPLETED
    match.reported_by = user
    match.reported_at = datetime.datetime(
        2026,
        4,
        21,
        10,
        0,
        tzinfo=datetime.UTC,
    )
    match.save()
    match.refresh_from_db()
    return match


@pytest.mark.django_db
class TestResolve4TeamSE:
    """Spec §9.3.1."""

    def test_completing_sf1_fills_final_home(self):
        user = UserFactory()
        _stage, m = _se_stage(bracket_size=4, team_count=4)
        sf1, final, third = m["SF1"], m["F"], m["3RD"]
        assert final.home_team is None
        assert final.away_team is None

        _complete(sf1, 3, 1, user)
        written = resolve_downstream_placeholders(sf1)

        assert written == 2  # F.home + 3RD.home
        final.refresh_from_db()
        third.refresh_from_db()
        assert final.home_team_id == sf1.home_team_id
        assert third.home_team_id == sf1.away_team_id  # bronze gets loser
        assert final.away_team is None  # SF2 not done
        assert third.away_team is None
        # Round-3 pin: dep.version bumps from 0 to 1 on the first
        # resolver write (spec §4: "runs full validation, bumps
        # version").
        assert final.version == 1
        assert third.version == 1

    def test_second_call_is_noop(self):
        user = UserFactory()
        _stage, m = _se_stage(bracket_size=4, team_count=4)
        sf1 = m["SF1"]

        _complete(sf1, 3, 1, user)
        first = resolve_downstream_placeholders(sf1)
        final_before = m["F"]
        final_before.refresh_from_db()
        version_before = final_before.version

        second = resolve_downstream_placeholders(sf1)
        final_after = m["F"]
        final_after.refresh_from_db()

        assert first == 2
        assert second == 0
        assert final_after.version == version_before


@pytest.mark.django_db
class TestBronzeMatchRouting:
    """Spec §9.3.3."""

    def test_bronze_receives_sf_losers_not_winners(self):
        user = UserFactory()
        _stage, m = _se_stage(bracket_size=4, team_count=4, has_third_place_match=True)
        sf1, sf2, final, third = m["SF1"], m["SF2"], m["F"], m["3RD"]

        _complete(sf1, 3, 1, user)
        _complete(sf2, 0, 2, user)
        resolve_downstream_placeholders(sf1)
        resolve_downstream_placeholders(sf2)

        final.refresh_from_db()
        third.refresh_from_db()
        assert final.home_team_id == sf1.home_team_id
        assert final.away_team_id == sf2.away_team_id
        assert third.home_team_id == sf1.away_team_id  # SF1 loser
        assert third.away_team_id == sf2.home_team_id  # SF2 loser

    def test_no_bronze_when_feature_off(self):
        user = UserFactory()
        _stage, m = _se_stage(bracket_size=4, team_count=4, has_third_place_match=False)
        assert "3RD" not in m
        sf1 = m["SF1"]
        _complete(sf1, 3, 1, user)
        written = resolve_downstream_placeholders(sf1)
        assert written == 1  # only F.home populated


@pytest.mark.django_db
class TestInvalidFeederRefused:
    """Codex round-1 finding: bad feeder data must fail loud, not
    silently misroute."""

    def test_bye_feeder_refused(self):
        _stage, m = _se_stage(bracket_size=4, team_count=4)
        # Any match in the stage; flipping is_bye via bulk update
        # because save() would auto-canonicalise the row into a
        # full bye shape we don't need here.
        sf1 = m["SF1"]
        Match.objects.filter(pk=sf1.pk).update(is_bye=True)
        sf1.refresh_from_db()
        with pytest.raises(FixtureGenerationError, match=r"bye feeder"):
            resolve_downstream_placeholders(sf1)

    def test_completed_tied_feeder_via_bulk_path_refused(self):
        """Task 1's validator rejects SE draws at .save(). This
        test simulates a bulk-update path that slips past
        validation: status=completed + tied goals. The resolver
        must refuse rather than clear scheduled deps."""
        _stage, m = _se_stage(bracket_size=4, team_count=4)
        sf1 = m["SF1"]
        Match.objects.filter(pk=sf1.pk).update(
            status=Match.Status.COMPLETED,
            home_goals=2,
            away_goals=2,
            home_points=1,
            away_points=1,
        )
        sf1.refresh_from_db()
        with pytest.raises(FixtureGenerationError, match=r"no winner could be determined"):
            resolve_downstream_placeholders(sf1)

    def test_scheduled_feeder_still_clears_deps(self):
        """Scheduled feeders with winner=None, loser=None are the
        reopen clearing path — must NOT be refused by the new guard."""
        user = UserFactory()
        _stage, m = _se_stage(bracket_size=4, team_count=4)
        sf1, final = m["SF1"], m["F"]
        _complete(sf1, 3, 1, user)
        resolve_downstream_placeholders(sf1)
        final.refresh_from_db()
        assert final.home_team_id == sf1.home_team_id

        Match.objects.filter(pk=sf1.pk).update(
            status=Match.Status.SCHEDULED,
            home_goals=None,
            away_goals=None,
            home_points=None,
            away_points=None,
            reported_by=None,
            reported_at=None,
        )
        sf1.refresh_from_db()
        # Must NOT raise (scheduled status, deliberate clear).
        written = resolve_downstream_placeholders(sf1)
        assert written >= 1
        final.refresh_from_db()
        assert final.home_team is None


@pytest.mark.django_db
class TestReopenRaisesOnCompletedDep:
    """Spec §9.3.6. Caller (#29) must reopen dependents before
    re-invoking the resolver on a reopened feeder."""

    def test_raises_when_dep_is_completed(self):
        user = UserFactory()
        _stage, m = _se_stage(bracket_size=4, team_count=4)
        sf1, sf2, final = m["SF1"], m["SF2"], m["F"]

        _complete(sf1, 3, 1, user)
        _complete(sf2, 2, 0, user)
        resolve_downstream_placeholders(sf1)
        resolve_downstream_placeholders(sf2)
        final.refresh_from_db()
        _complete(final, 1, 0, user)

        # Simulate #29 dropping SF1 back to scheduled WITHOUT
        # reopening F first. Bulk .update() is the only way past
        # the _ALLOWED_NEXT_STATUS guard.
        Match.objects.filter(pk=sf1.pk).update(
            status=Match.Status.SCHEDULED,
            home_goals=None,
            away_goals=None,
            home_points=None,
            away_points=None,
            reported_by=None,
            reported_at=None,
        )
        sf1.refresh_from_db()

        with pytest.raises(FixtureGenerationError, match=r"reopen it first"):
            resolve_downstream_placeholders(sf1)


@pytest.mark.django_db
class TestReopenClearsScheduledDep:
    """Spec §9.3.5. When a feeder is reopened and the downstream dep
    is still scheduled, the resolver clears the dep's team slot."""

    def test_reopen_clears_final_home(self):
        user = UserFactory()
        _stage, m = _se_stage(bracket_size=4, team_count=4)
        sf1, final = m["SF1"], m["F"]

        _complete(sf1, 3, 1, user)
        resolve_downstream_placeholders(sf1)
        final.refresh_from_db()
        assert final.home_team_id == sf1.home_team_id

        Match.objects.filter(pk=sf1.pk).update(
            status=Match.Status.SCHEDULED,
            home_goals=None,
            away_goals=None,
            home_points=None,
            away_points=None,
            reported_by=None,
            reported_at=None,
        )
        sf1.refresh_from_db()

        written = resolve_downstream_placeholders(sf1)
        final.refresh_from_db()

        assert written == 2  # F.home + 3RD.home cleared
        assert final.home_team is None

    def test_cancelled_feeder_clears_scheduled_deps(self):
        """§9.3.7 equivalent for a cancelled feeder. Cancelled is a
        terminal status with no result, so _winner_loser returns
        (None, None) and the entry guard does NOT fire (the guard
        scopes to COMPLETED / FORFEITED / WITHDRAWN_FORFEIT).
        Scheduled deps have their home slot cleared identically to
        the reopen path."""
        user = UserFactory()
        _stage, m = _se_stage(bracket_size=4, team_count=4)
        sf1, final = m["SF1"], m["F"]
        _complete(sf1, 3, 1, user)
        resolve_downstream_placeholders(sf1)
        final.refresh_from_db()
        assert final.home_team_id == sf1.home_team_id

        Match.objects.filter(pk=sf1.pk).update(
            status=Match.Status.CANCELLED,
            home_goals=None,
            away_goals=None,
            home_points=None,
            away_points=None,
        )
        sf1.refresh_from_db()

        written = resolve_downstream_placeholders(sf1)
        final.refresh_from_db()
        assert written >= 1
        assert final.home_team is None


@pytest.mark.django_db
class TestResolve8TeamSE:
    """Spec §9.3.2: multi-round propagation."""

    def test_qf_completions_fill_sfs_not_final(self):
        user = UserFactory()
        _stage, m = _se_stage(bracket_size=8, team_count=8)
        qf1, qf2, qf3, qf4 = m["QF1"], m["QF2"], m["QF3"], m["QF4"]
        sf1, sf2, final = m["SF1"], m["SF2"], m["F"]

        # Generator seed walk [1,8,4,5,2,7,3,6]: QF1/QF2 feed SF1,
        # QF3/QF4 feed SF2. Assertions below check only relative
        # consistency via FK equality, not specific seeds.
        _complete(qf1, 2, 0, user)
        resolve_downstream_placeholders(qf1)
        sf1.refresh_from_db()
        assert sf1.home_team_id == qf1.home_team_id
        assert sf1.away_team is None
        final.refresh_from_db()
        assert final.home_team is None

        _complete(qf2, 1, 2, user)
        resolve_downstream_placeholders(qf2)
        sf1.refresh_from_db()
        assert sf1.away_team_id == qf2.away_team_id  # QF2 away won

        _complete(qf3, 3, 0, user)
        _complete(qf4, 0, 1, user)
        resolve_downstream_placeholders(qf3)
        resolve_downstream_placeholders(qf4)
        sf2.refresh_from_db()
        assert sf2.home_team_id == qf3.home_team_id
        assert sf2.away_team_id == qf4.away_team_id
        final.refresh_from_db()
        assert final.home_team is None  # SFs not done


@pytest.mark.django_db
class TestForfeitFeeder:
    """Spec §9.3.7."""

    def test_forfeit_home_awarded_routes_correctly(self):
        user = UserFactory()
        stage, m = _se_stage(bracket_size=4, team_count=4)
        sf1, final, third = m["SF1"], m["F"], m["3RD"]

        t = stage.league.tournament
        # SF1 forfeited with home awarded. Goals stay null for
        # forfeit; points pair identifies the awarded side.
        sf1.status = Match.Status.FORFEITED
        sf1.home_points = t.points_win
        sf1.away_points = 0
        sf1.reported_by = user
        sf1.reported_at = datetime.datetime(
            2026,
            4,
            21,
            10,
            0,
            tzinfo=datetime.UTC,
        )
        sf1.save()

        resolve_downstream_placeholders(sf1)

        final.refresh_from_db()
        third.refresh_from_db()
        assert final.home_team_id == sf1.home_team_id  # winner
        assert third.home_team_id == sf1.away_team_id  # loser

    def test_withdrawn_forfeit_routes_correctly(self):
        """Parallel to test_forfeit_home_awarded_routes_correctly
        but exercising the WITHDRAWN_FORFEIT status. Same points
        pair identifies the surviving side; same routing logic."""
        user = UserFactory()
        stage, m = _se_stage(bracket_size=4, team_count=4)
        sf1, final, third = m["SF1"], m["F"], m["3RD"]

        t = stage.league.tournament
        # withdrawn_forfeit uses 0:0 goals; points pair identifies
        # the side that did NOT withdraw (home, in this case).
        sf1.status = Match.Status.WITHDRAWN_FORFEIT
        sf1.home_goals = 0
        sf1.away_goals = 0
        sf1.home_points = t.points_win
        sf1.away_points = 0
        sf1.reported_by = user
        sf1.reported_at = datetime.datetime(
            2026,
            4,
            21,
            10,
            0,
            tzinfo=datetime.UTC,
        )
        sf1.save()

        resolve_downstream_placeholders(sf1)

        final.refresh_from_db()
        third.refresh_from_db()
        assert final.home_team_id == sf1.home_team_id  # surviving side
        assert third.home_team_id == sf1.away_team_id  # withdrawing side


@pytest.mark.django_db(transaction=True)
class TestConcurrentResolution:
    """Spec §9.3.8. Two feeders resolving into the same F must
    serialise on the dependent row."""

    @pytest.mark.skipif(
        connection.vendor != "postgresql",
        reason="select_for_update is a documented no-op on SQLite.",
    )
    def test_both_sfs_resolve_into_final(self):
        user = UserFactory()
        _stage, m = _se_stage(bracket_size=4, team_count=4)
        sf1, sf2, final = m["SF1"], m["SF2"], m["F"]
        _complete(sf1, 3, 1, user)
        _complete(sf2, 2, 0, user)

        errors = []

        def resolve(pk):
            try:
                with transaction.atomic():
                    feeder = Match.objects.select_for_update().get(pk=pk)
                    resolve_downstream_placeholders(feeder)
            except Exception as exc:
                errors.append(exc)

        t1 = threading.Thread(target=resolve, args=(sf1.pk,))
        t2 = threading.Thread(target=resolve, args=(sf2.pk,))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        assert not errors, errors
        final.refresh_from_db()
        assert final.home_team_id == sf1.home_team_id
        assert final.away_team_id == sf2.home_team_id  # SF2 home won


@pytest.mark.django_db(transaction=True)
class TestAtomicGuard:
    """Codex round-1 finding: the in_atomic_block guard needs a
    regression test. Uses transaction=True to opt out of the
    default atomic wrapper so the check fires."""

    def test_call_outside_atomic_raises_runtimeerror(self):
        user = UserFactory()
        _stage, m = _se_stage(bracket_size=4, team_count=4)
        sf1 = m["SF1"]
        _complete(sf1, 3, 1, user)

        # No transaction.atomic() wrapper here — the guard should
        # raise RuntimeError before touching the DB.
        with pytest.raises(RuntimeError, match=r"transaction\.atomic"):
            resolve_downstream_placeholders(sf1)


@pytest.mark.django_db
class TestCrossTournamentIsolation:
    """Round-2 review: the resolver must not touch dependents in a
    different tournament even when placeholder strings collide."""

    def test_resolver_does_not_cross_tournament_boundary(self):
        user = UserFactory()

        # Tournament A: 4-team SE with league abbrev "LW" and a
        # complete SF1.
        tournament_a = TournamentFactory(has_third_place_match=True)
        league_a = LeagueFactory(tournament=tournament_a, abbrev="LW")
        stage_a = StageFactory(league=league_a, stage_type=STAGE_TYPE_SINGLE_ELIM, order=1)
        SoccerStageConfigFactory(stage=stage_a, se_bracket_size=4)
        for seed in range(1, 5):
            StageEntryFactory(stage=stage_a, seed=seed)
        matches_a = generate_single_elim(stage_a)
        by_label_a = {m.code.rsplit(":", 1)[-1]: m for m in matches_a}

        # Tournament B: 4-team SE with the SAME league abbrev so
        # placeholder strings collide at the "Winner of LW#1:SF1"
        # text level.
        tournament_b = TournamentFactory(has_third_place_match=True)
        league_b = LeagueFactory(tournament=tournament_b, abbrev="LW")
        stage_b = StageFactory(league=league_b, stage_type=STAGE_TYPE_SINGLE_ELIM, order=1)
        SoccerStageConfigFactory(stage=stage_b, se_bracket_size=4)
        for seed in range(1, 5):
            StageEntryFactory(stage=stage_b, seed=seed)
        matches_b = generate_single_elim(stage_b)
        by_label_b = {m.code.rsplit(":", 1)[-1]: m for m in matches_b}

        # Sanity: codes collide by design.
        assert by_label_a["SF1"].code == by_label_b["SF1"].code
        assert by_label_a["F"].home_placeholder == by_label_b["F"].home_placeholder

        # Complete SF1 in tournament A and resolve.
        sf1_a = by_label_a["SF1"]
        _complete(sf1_a, 3, 1, user)
        resolve_downstream_placeholders(sf1_a)

        # Tournament A's final populated, tournament B's final
        # untouched.
        final_a = by_label_a["F"]
        final_b = by_label_b["F"]
        final_a.refresh_from_db()
        final_b.refresh_from_db()
        assert final_a.home_team_id == sf1_a.home_team_id
        assert final_b.home_team is None
        assert final_b.away_team is None
