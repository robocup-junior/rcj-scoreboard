import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [
    ("core", "0031_merge_0028_user_nav_sport_order_0030_merge"),
    ("soccer", "0035_referee_login_email"),
]
AFTER = [("soccer", "0036_soccerstageconfig_third_place_match")]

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
        apps.get_model("soccer", "Match").objects.all().delete()
        apps.get_model("soccer", "SoccerStageConfig").objects.all().delete()
    _migrate(executor.loader.graph.leaf_nodes())


def _knockout(apps, abbrev, *, tournament_flag, codes=()):
    Tournament = apps.get_model("core", "Tournament")
    League = apps.get_model("core", "League")
    Stage = apps.get_model("core", "Stage")
    Config = apps.get_model("soccer", "SoccerStageConfig")
    Match = apps.get_model("soccer", "Match")
    tournament = Tournament.objects.create(
        name=abbrev,
        slug=abbrev.lower(),
        start_date="2026-01-01",
        end_date="2026-01-02",
        has_third_place_match=tournament_flag,
    )
    league = League.objects.create(tournament=tournament, name=abbrev, abbrev=abbrev, order=1)
    stage = Stage.objects.create(
        league=league, name="KO", order=1, league_app="soccer", stage_type="single_elim"
    )
    Config.objects.create(stage=stage, se_bracket_size=4)
    for sequence, code in enumerate(codes, start=1):
        Match.objects.create(stage=stage, sequence=sequence, code=f"{abbrev}#1:{code}")
    return stage.pk


def test_backfill_reads_generated_third_place_rows_first_then_the_tournament_flag(old_apps):
    # Flag on, but the bracket was generated without a third-place match.
    generated_without = _knockout(old_apps, "AAA", tournament_flag=True, codes=["SF1", "SF2", "F"])
    # Flag off now, but the bracket has a third-place match.
    generated_with = _knockout(
        old_apps, "BBB", tournament_flag=False, codes=["SF1", "SF2", "F", "3RD"]
    )
    # No fixtures yet: copy the tournament flag.
    pending_on = _knockout(old_apps, "CCC", tournament_flag=True)
    pending_off = _knockout(old_apps, "DDD", tournament_flag=False)

    new_apps = _migrate(AFTER)

    Config = new_apps.get_model("soccer", "SoccerStageConfig")
    got = dict(Config.objects.values_list("stage_id", "third_place_match"))
    assert got == {
        generated_without: False,
        generated_with: True,
        pending_on: True,
        pending_off: False,
    }
