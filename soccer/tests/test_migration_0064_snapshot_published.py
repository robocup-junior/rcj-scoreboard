"""0064: every published match gets a snapshot of its current values; internal ones get none."""

import datetime

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [("soccer", "0063_match_published_snapshot")]
AFTER = [("soccer", "0064_snapshot_published_matches")]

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


def test_published_matches_get_a_snapshot_that_equals_their_values(old_apps):
    Tournament = old_apps.get_model("core", "Tournament")
    League = old_apps.get_model("core", "League")
    Stage = old_apps.get_model("core", "Stage")
    Match = old_apps.get_model("soccer", "Match")
    tournament = Tournament.objects.create(
        name="T", slug="t", start_date="2026-01-01", end_date="2026-01-02"
    )
    league = League.objects.create(
        tournament=tournament, name="Soccer", abbrev="SO", league_type="soccer", order=0
    )
    stage = Stage.objects.create(
        league=league, name="S", order=0, league_app="soccer", stage_type="swiss", status="open"
    )
    when = datetime.datetime(2026, 1, 1, 10, tzinfo=datetime.UTC)
    published = Match.objects.create(
        stage=stage, sequence=1, code="a", visibility="published", scheduled_start=when,
        duration=datetime.timedelta(minutes=18), home_placeholder="Winner of SO#0:SF1",
        hide_placeholders=True, status="cancelled",
    )  # fmt: skip
    undated = Match.objects.create(stage=stage, sequence=2, code="b", visibility="published")
    internal = Match.objects.create(stage=stage, sequence=3, code="c", visibility="internal")

    new_apps = _migrate(AFTER)

    Match = new_apps.get_model("soccer", "Match")
    snap = Match.objects.get(pk=published.pk).published_snapshot
    assert snap == {
        "start": when.isoformat(),
        "duration": 1080.0,
        "field": None,
        "home_team": None,
        "away_team": None,
        "home_placeholder": "Winner of SO#0:SF1",
        "away_placeholder": "",
        "hide_placeholders": True,
        "cancelled": True,
    }
    assert Match.objects.get(pk=undated.pk).published_snapshot["start"] is None
    assert Match.objects.get(pk=internal.pk).published_snapshot is None


def test_nothing_reads_as_changed_after_the_migration(old_apps):
    # The real model computes the same snapshot as the migration wrote.
    Tournament = old_apps.get_model("core", "Tournament")
    League = old_apps.get_model("core", "League")
    Stage = old_apps.get_model("core", "Stage")
    Match = old_apps.get_model("soccer", "Match")
    tournament = Tournament.objects.create(
        name="T", slug="t2", start_date="2026-01-01", end_date="2026-01-02"
    )
    league = League.objects.create(
        tournament=tournament, name="Soccer", abbrev="SO", league_type="soccer", order=0
    )
    stage = Stage.objects.create(
        league=league, name="S", order=0, league_app="soccer", stage_type="swiss", status="open"
    )
    pk = Match.objects.create(
        stage=stage, sequence=1, code="a", visibility="published",
        scheduled_start=datetime.datetime(2026, 1, 1, 10, tzinfo=datetime.UTC),
        duration=datetime.timedelta(minutes=18),
    ).pk  # fmt: skip

    _migrate(AFTER)
    _migrate(MigrationExecutor(connection).loader.graph.leaf_nodes())

    from soccer.models import Match as RealMatch

    match = RealMatch.objects.get(pk=pk)
    assert match.published_snapshot is not None and match.publish_state == "published"
