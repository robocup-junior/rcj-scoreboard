"""0046 gives existing soccer profiles "before every game"; other leagues keep once a day."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("core", "0035_eventblock"), ("soccer", "0045_kicker_value_choice")]
AFTER = [("soccer", "0046_inspection_mode")]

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
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())


def test_existing_profiles_get_every_game_except_outside_soccer(old_apps):
    Tournament = old_apps.get_model("core", "Tournament")
    League = old_apps.get_model("core", "League")
    Profile = old_apps.get_model("soccer", "LeagueInspectionProfile")
    tournament = Tournament.objects.create(
        name="T", slug="t", start_date="2026-01-01", end_date="2026-01-02"
    )
    ids = {}
    for order, league_type in enumerate(("soccer", "rescue", "onstage")):
        league = League.objects.create(
            tournament=tournament,
            name=league_type,
            abbrev=league_type[:2],
            league_type=league_type,
            order=order,
        )
        ids[league_type] = Profile.objects.create(
            league=league, category="infrared" if league_type == "soccer" else league_type
        ).pk

    new_apps = _migrate(AFTER)

    modes = {
        league_type: new_apps.get_model("soccer", "LeagueInspectionProfile").objects.get(pk=pk).mode
        for league_type, pk in ids.items()
    }
    assert modes == {"soccer": "every_game", "rescue": "daily", "onstage": "daily"}
