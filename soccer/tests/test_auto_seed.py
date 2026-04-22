"""Tests for soccer.services.auto_seed (#25).

See docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md.
"""

import pytest

from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
)
from soccer.services import AutoSeedError, AutoSeedResult, AutoSeedTieAtCut
from soccer.services.auto_seed import auto_seed_from_source
from soccer.tests.factories import SoccerStageConfigFactory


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

    def test_refuses_source_order_after_or_equal_to_target(self):
        # Test source.order > target.order (also covers >= via clean() validation)
        league = LeagueFactory()
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM, league=league, order=5)
        source = StageFactory(league=league, order=10)
        SoccerStageConfigFactory(stage=target, se_bracket_size=4)
        from soccer.models import SoccerStageConfig

        SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=source)

        with pytest.raises(AutoSeedError, match="before"):
            auto_seed_from_source(target)

    def test_refuses_source_order_after_target_v2(self):
        # Another test variant: source.order at target.order + 1
        league = LeagueFactory()
        target = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM, league=league, order=3)
        source = StageFactory(league=league, order=4)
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
