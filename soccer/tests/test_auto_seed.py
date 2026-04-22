"""Tests for soccer.services.auto_seed (#25).

See docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md.
"""

import pytest
from django.utils import timezone

from core.models import StageEntry
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    UserFactory,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)
from soccer.services import AutoSeedError, AutoSeedResult, AutoSeedTieAtCut
from soccer.services.auto_seed import auto_seed_from_source
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory


def test_error_types_are_importable():
    assert issubclass(AutoSeedTieAtCut, AutoSeedError)
    assert AutoSeedResult.__dataclass_fields__.keys() == {"entries", "tied_at_cut"}


def test_service_function_is_importable():
    assert callable(auto_seed_from_source)


def _se_target_with_source(*, source, se_bracket_size=4):
    """Build an SE target Stage with soccer_config pointing at ``source``.

    Uses SoccerStageConfigFactory then .update() so we don't have to
    pre-create the source before the target's order. Callers that
    care about order should pass ``source.order`` explicitly when
    building the target stage.
    """
    from soccer.models import SoccerStageConfig

    target = StageFactory(
        stage_type=STAGE_TYPE_SINGLE_ELIM,
        league=source.league,
        order=source.order + 1,
    )
    SoccerStageConfigFactory(stage=target, se_bracket_size=se_bracket_size)
    SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=source)
    return target


def _make_source_with_two_teams(order=1, league=None):
    """Minimal source stage with two active entries; matches optional.

    Handy for preflight tests that don't need scored matches.
    """
    source = StageFactory(
        stage_type=STAGE_TYPE_SINGLE_ELIM,
        order=order,
        league=league if league else LeagueFactory(),
    )
    SoccerStageConfigFactory(stage=source, se_bracket_size=2)
    for _ in range(2):
        StageEntryFactory(stage=source)
    return source


@pytest.mark.django_db
class TestTargetConfigPreflight:
    def test_refuses_non_se_target(self):
        """v1 supports SE targets only (spec §0, §7)."""
        target = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=target, rr_legs=1)
        with pytest.raises(AutoSeedError, match="single_elim"):
            auto_seed_from_source(target)

    def test_refuses_swiss_target(self):
        target = StageFactory(stage_type=STAGE_TYPE_SWISS)
        SoccerStageConfigFactory(stage=target, swiss_rounds=3)
        with pytest.raises(AutoSeedError, match="single_elim"):
            auto_seed_from_source(target)

    def test_refuses_missing_soccer_config(self):
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        # No SoccerStageConfigFactory call.
        with pytest.raises(AutoSeedError, match="SoccerStageConfig"):
            auto_seed_from_source(target)

    def test_refuses_missing_seed_source_stage(self):
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        # seed_source_stage defaults to None on the factory.
        with pytest.raises(AutoSeedError, match="seed_source_stage"):
            auto_seed_from_source(target)


@pytest.mark.django_db
class TestSourceInvariantsPreflight:
    def test_refuses_cross_league_source(self):
        t = TournamentFactory()
        league_a = LeagueFactory(tournament=t)
        league_b = LeagueFactory(tournament=t)
        source = StageFactory(league=league_a, order=1)
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM, league=league_b, order=2)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=source)

        with pytest.raises(AutoSeedError, match="same league"):
            auto_seed_from_source(target)

    def test_refuses_source_order_after_target(self):
        source = StageFactory(order=10)
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM, league=source.league, order=5)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=source)

        with pytest.raises(AutoSeedError, match="before"):
            auto_seed_from_source(target)

    def test_refuses_self_seeded_source(self):
        """seed_source_stage == target would self-reference; not
        physically constructible via clean() but worth a defensive check."""
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=target)

        with pytest.raises(AutoSeedError, match="itself"):
            auto_seed_from_source(target)


@pytest.mark.django_db
class TestTargetStatePreflight:
    def test_refuses_when_target_has_completed_match(self):
        source = _make_source_with_two_teams()
        target = _se_target_with_source(source=source)
        home_team = TeamFactory(league=target.league)
        away_team = TeamFactory(league=target.league)
        m = MatchFactory(stage=target, home_team=home_team, away_team=away_team)
        m.status = Match.Status.COMPLETED
        m.home_goals = 1
        m.away_goals = 0
        m.reported_by = UserFactory()
        m.reported_at = timezone.now()
        m.save()

        with pytest.raises(AutoSeedError, match="completed"):
            auto_seed_from_source(target)

    def test_refuses_when_target_has_scheduled_match(self):
        source = _make_source_with_two_teams()
        target = _se_target_with_source(source=source)
        MatchFactory(stage=target)

        with pytest.raises(AutoSeedError, match="reset fixtures"):
            auto_seed_from_source(target)

    def test_refuses_when_target_has_advanced_entry(self):
        source = _make_source_with_two_teams()
        target = _se_target_with_source(source=source)
        StageEntryFactory(stage=target, status=StageEntry.Status.ADVANCED)

        with pytest.raises(AutoSeedError, match="advanced"):
            auto_seed_from_source(target)

    def test_refuses_when_target_has_eliminated_entry(self):
        source = _make_source_with_two_teams()
        target = _se_target_with_source(source=source)
        StageEntryFactory(stage=target, status=StageEntry.Status.ELIMINATED)

        with pytest.raises(AutoSeedError, match="eliminated"):
            auto_seed_from_source(target)
