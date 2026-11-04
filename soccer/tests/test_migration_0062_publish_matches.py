"""0061/0062 and core 0060: matches of OPEN or COMPLETE stages are published, DRAFT stay
internal; team events collapse to internal/published. Applied to rows made before the change."""

import datetime

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

BEFORE = [
    ("core", "0061_team_country_to_regions"),
    ("soccer", "0061_referee_wants_and_preference"),
]
AFTER = [
    ("core", "0060_publishing_team_event_visibility"),
    ("soccer", "0062_publish_matches_of_open_stages"),
]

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


def test_matches_follow_their_stage_status_and_team_events_use_two_levels(old_apps):
    Tournament = old_apps.get_model("core", "Tournament")
    League = old_apps.get_model("core", "League")
    Stage = old_apps.get_model("core", "Stage")
    Match = old_apps.get_model("soccer", "Match")
    TeamEvent = old_apps.get_model("core", "TeamEvent")
    tournament = Tournament.objects.create(
        name="T", slug="t", start_date="2026-01-01", end_date="2026-01-02"
    )
    league = League.objects.create(
        tournament=tournament, name="Soccer", abbrev="SO", league_type="soccer", order=0
    )
    matches = {}
    for order, status in enumerate(("draft", "open", "complete")):
        stage = Stage.objects.create(
            league=league, name=status, order=order, league_app="soccer", stage_type="swiss",
            status=status,
        )  # fmt: skip
        matches[status] = [
            Match.objects.create(stage=stage, sequence=n, code=f"{status}-{n}").pk for n in (1, 2)
        ]
    when = datetime.datetime(2026, 1, 1, 10, tzinfo=datetime.UTC)
    events = {
        level: TeamEvent.objects.create(
            tournament=tournament,
            name=level,
            starts_at=when,
            ends_at=when + datetime.timedelta(minutes=15),
            visibility=level,
        ).pk
        for level in ("draft", "teams", "public")
    }

    new_apps = _migrate(AFTER)

    Match = new_apps.get_model("soccer", "Match")
    seen = {
        status: {m.visibility for m in Match.objects.filter(pk__in=pks)}
        for status, pks in matches.items()
    }
    assert seen == {"draft": {"internal"}, "open": {"published"}, "complete": {"published"}}
    assert all(
        m.published_at is not None for m in Match.objects.filter(visibility="published")
    ) and all(m.published_at is None for m in Match.objects.filter(visibility="internal"))
    assert not Match.objects.filter(hide_placeholders=True).exists()
    TeamEvent = new_apps.get_model("core", "TeamEvent")
    levels = {name: TeamEvent.objects.get(pk=pk).visibility for name, pk in events.items()}
    assert levels == {"draft": "internal", "teams": "published", "public": "published"}
    # Stage.status stays: Rescue still reads it.
    Stage = new_apps.get_model("core", "Stage")
    assert sorted(Stage.objects.values_list("status", flat=True)) == ["complete", "draft", "open"]
