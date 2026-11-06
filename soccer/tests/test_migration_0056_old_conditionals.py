"""0056: Conditional results recorded before conditions existed become cleared by the committee."""

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

CORE = ("core", "0056_league_tiebreak_order")
BEFORE = [CORE, ("soccer", "0055_inspection_switched_off_keys")]
AFTER = [CORE, ("soccer", "0056_inspection_conditions")]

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


def _seed(apps):
    Tournament = apps.get_model("core", "Tournament")
    League = apps.get_model("core", "League")
    Team = apps.get_model("core", "Team")
    Robot = apps.get_model("soccer", "Robot")
    Inspection = apps.get_model("soccer", "Inspection")
    tournament = Tournament.objects.create(
        name="T", slug="t", start_date="2026-01-01", end_date="2026-01-02"
    )
    league = League.objects.create(
        tournament=tournament, name="S", abbrev="S", league_type="soccer", order=0
    )
    team = Team.objects.create(league=league, name="A")
    return {
        result: Inspection.objects.create(
            robot=Robot.objects.create(team=team, number=number, name="r"),
            inspection_date="2026-01-01",
            result=result,
        )
        for number, result in enumerate(("conditional", "pass"), start=1)
    }


def test_old_conditionals_are_cleared_and_the_reverse_reopens_them(old_apps):
    rows = _seed(old_apps)
    new_apps = _migrate(AFTER)
    Inspection = new_apps.get_model("soccer", "Inspection")
    cond = Inspection.objects.get(pk=rows["conditional"].pk)
    assert cond.cleared_at is not None
    assert cond.cleared_how == "committee"
    assert cond.clear_note == "Recorded before conditions existed"
    assert Inspection.objects.get(pk=rows["pass"].pk).cleared_at is None

    old = _migrate(BEFORE).get_model("soccer", "Inspection")
    assert old.objects.filter(pk=rows["conditional"].pk).exists()
    again = _migrate(AFTER).get_model("soccer", "Inspection")
    assert again.objects.get(pk=rows["conditional"].pk).cleared_how == "committee"


def test_each_tournament_gets_one_summary_entry_for_the_rows_it_cleared(old_apps):
    from auditlog.models import LogEntry

    rows = _seed(old_apps)
    tournament_id = rows["conditional"].robot.team.league.tournament_id
    _migrate(AFTER)
    entries = LogEntry.objects.filter(
        additional_data__migration="soccer.0056_inspection_conditions"
    )
    assert [e.additional_data["tournament_id"] for e in entries] == [tournament_id]
    data = entries[0].additional_data
    assert data["source"] == "system"
    assert "1 conditional results marked cleared by the committee" in data["note"]
    assert LogEntry.objects.filter(additional_data__tournament_id=tournament_id).count() == 1
