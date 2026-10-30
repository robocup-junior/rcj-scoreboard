"""The cut stored on a source stage becomes "places 1-N" on the stage that receives the teams."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [
    ("core", "0036_stageround_paired_at"),
    ("soccer", "0046_merge_rest_strategies_importance_override"),
    ("soccer", "0044_soccerstageconfig_knockout_format"),
]
AFTER = [("soccer", "0047_stage_intake_places")]

pytestmark = pytest.mark.django_db(transaction=True)


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.fixture
def old_apps():
    apps = _migrate(BEFORE)
    yield apps
    executor = MigrationExecutor(connection)
    if AFTER[0] not in executor.loader.applied_migrations:
        apps.get_model("soccer", "SoccerStageConfig").objects.all().delete()
        apps.get_model("core", "Stage").objects.all().delete()
    _migrate(executor.loader.graph.leaf_nodes())


def _league(apps, slug):
    tournament = apps.get_model("core", "Tournament").objects.create(
        name=slug, slug=slug, start_date="2026-01-01", end_date="2026-01-02"
    )
    return apps.get_model("core", "League").objects.create(
        tournament=tournament, name=slug, abbrev=slug.upper(), league_type="soccer", order=1
    )


def _stage(apps, league, order, stage_type, **config):
    stage = apps.get_model("core", "Stage").objects.create(
        league=league, name=f"S{order}", stage_type=stage_type, order=order
    )
    apps.get_model("soccer", "SoccerStageConfig").objects.create(stage=stage, **config)
    return stage


def test_the_sources_cut_moves_onto_the_stage_it_feeds(old_apps):
    league = _league(old_apps, "t1")
    swiss = _stage(old_apps, league, 1, "swiss", swiss_rounds=3, num_qualifiers=4)
    finals = _stage(
        old_apps, league, 2, "single_elim", se_bracket_size=4, seed_source_stage_id=swiss.pk
    )
    consolation = _stage(
        old_apps, league, 3, "single_elim", se_bracket_size=4, seed_source_stage_id=swiss.pk
    )
    lone = _stage(old_apps, league, 4, "round_robin", rr_legs=1)
    no_cut = _stage(old_apps, league, 5, "swiss", swiss_rounds=2)
    free = _stage(old_apps, league, 6, "round_robin", rr_legs=1, seed_source_stage_id=no_cut.pk)

    new_apps = _migrate(AFTER)

    Config = new_apps.get_model("soccer", "SoccerStageConfig")
    for receiver in (finals, consolation):
        config = Config.objects.get(stage_id=receiver.pk)
        assert (config.takes_from_place, config.takes_to_place) == (1, 4)
    # A stage nobody feeds, or fed without a cut, takes every team (no last place).
    for stage in (swiss, lone, no_cut, free):
        config = Config.objects.get(stage_id=stage.pk)
        assert (config.takes_from_place, config.takes_to_place) == (1, None)
    assert not any(f.name == "num_qualifiers" for f in Config._meta.get_fields())


def test_migrating_back_restores_the_cut_on_the_source(old_apps):
    league = _league(old_apps, "t2")
    swiss = _stage(old_apps, league, 1, "swiss", swiss_rounds=3, num_qualifiers=3)
    _stage(old_apps, league, 2, "round_robin", rr_legs=1, seed_source_stage_id=swiss.pk)
    _migrate(AFTER)

    back = _migrate(BEFORE)

    assert (
        back.get_model("soccer", "SoccerStageConfig").objects.get(stage_id=swiss.pk).num_qualifiers
        == 3
    )
