"""0061/0062: matches of OPEN or COMPLETE stages are published, DRAFT stay internal. Applied to
rows made before the change. (Core 0060 no longer touches team events: their publish state is
lane C2's, step 3.)"""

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


def test_matches_follow_their_stage_status(old_apps):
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
    matches = {}
    for order, status in enumerate(("draft", "open", "complete")):
        stage = Stage.objects.create(
            league=league, name=status, order=order, league_app="soccer", stage_type="swiss",
            status=status,
        )  # fmt: skip
        matches[status] = [
            Match.objects.create(stage=stage, sequence=n, code=f"{status}-{n}").pk for n in (1, 2)
        ]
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
    # Stage.status stays: Rescue still reads it.
    Stage = new_apps.get_model("core", "Stage")
    assert sorted(Stage.objects.values_list("status", flat=True)) == ["complete", "draft", "open"]

    # B2: one summary entry per tournament, since the update bypasses the audit layer.
    from auditlog.models import LogEntry

    entries = LogEntry.objects.filter(
        additional_data__migration="soccer.0062_publish_matches_of_open_stages"
    )
    assert [e.additional_data["tournament_id"] for e in entries] == [tournament.pk]
    assert "4 match(es)" in entries[0].additional_data["note"]
    assert entries[0].additional_data["source"] == "system"
