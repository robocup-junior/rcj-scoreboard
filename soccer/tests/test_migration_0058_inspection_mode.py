"""0058: existing profiles keep once a day; soccer hosts get the one-time every-game offer."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("core", "0053_tournament_setup_template"), ("soccer", "0057_kicker_value_choice")]
AFTER = [("core", "0053_tournament_setup_template"), ("soccer", "0058_inspection_mode")]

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


def test_existing_profiles_keep_daily_and_soccer_ones_get_the_offer(old_apps):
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

    profiles = new_apps.get_model("soccer", "LeagueInspectionProfile").objects
    rows = {
        league_type: (profile.mode, profile.every_game_offer_dismissed)
        for league_type, pk in ids.items()
        for profile in [profiles.get(pk=pk)]
    }
    assert rows == {
        "soccer": ("daily", False),
        "rescue": ("daily", True),
        "onstage": ("daily", True),
    }
