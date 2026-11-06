"""Existing knockout rows are untouched by the single-round format (P-S2b)."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("core", "0055_tournament_setup_wizard"), ("soccer", "0055_inspection_switched_off_keys")]
AFTER = [("core", "0055_tournament_setup_wizard"), ("soccer", "0056_single_round_knockout")]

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
    if AFTER[1] not in executor.loader.applied_migrations:
        apps.get_model("soccer", "SoccerStageConfig").objects.all().delete()
        apps.get_model("core", "Stage").objects.all().delete()
    _migrate(executor.loader.graph.leaf_nodes())


def test_old_rows_keep_their_stored_format(old_apps):
    tournament = old_apps.get_model("core", "Tournament").objects.create(
        name="t", slug="t", start_date="2026-01-01", end_date="2026-01-02"
    )
    league = old_apps.get_model("core", "League").objects.create(
        tournament=tournament, name="t", abbrev="T", league_type="soccer", order=1
    )
    stored = {}
    for order, (fmt, size, third) in enumerate(
        [("bracket", 4, True), ("page_playoff", 3, False), ("final_third", 4, True)], start=1
    ):
        stage = old_apps.get_model("core", "Stage").objects.create(
            league=league, name=f"S{order}", stage_type="single_elim", order=order
        )
        old_apps.get_model("soccer", "SoccerStageConfig").objects.create(
            stage=stage,
            se_bracket_size=size,
            knockout_format=fmt,
            third_place_match=third,
        )
        stored[stage.pk] = (fmt, size, third)

    new_apps = _migrate(AFTER)

    Config = new_apps.get_model("soccer", "SoccerStageConfig")
    for pk, expected in stored.items():
        config = Config.objects.get(stage_id=pk)
        assert (
            config.knockout_format,
            config.se_bracket_size,
            config.third_place_match,
        ) == expected
