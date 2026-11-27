"""core 0082: every tournament has the four built-in field types with their names; a soccer type
on a built-in code is recoded with its fields and leagues; reverse leaves the rows."""

import datetime

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

DAY = datetime.date(2030, 3, 14)
BEFORE = [("core", "0081_table_type_label")]
AFTER = [("core", "0082_builtin_field_types")]


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.fixture
def at_leaf():
    yield
    executor = MigrationExecutor(connection)
    _migrate(executor.loader.graph.leaf_nodes())


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("at_leaf")
def test_built_ins_are_restored_and_a_clashing_code_is_moved():
    old = _migrate(BEFORE)
    Tournament = old.get_model("core", "Tournament")
    FieldType = old.get_model("core", "FieldType")
    Field = old.get_model("core", "Field")
    League = old.get_model("core", "League")
    t = Tournament.objects.create(
        name="T", slug="t-ft-builtin", region="germany", start_date=DAY, end_date=DAY
    )
    FieldType.objects.filter(tournament=t).delete()
    FieldType.objects.create(tournament=t, code="1v1", name="One on one", group="soccer", order=0)
    FieldType.objects.create(tournament=t, code="line", name="Track", group="soccer", order=10)
    FieldType.objects.create(tournament=t, code="arena", name="Maze", group="rescue", order=20)
    field = Field.objects.create(
        tournament=t, name="F1", short_name="F1", group="soccer", table_type="line"
    )
    league = League.objects.create(
        tournament=t, name="S", abbrev="S", order=1, league_type="soccer", table_type="line"
    )

    new = _migrate(AFTER)
    rows = {
        r.code: (r.name, r.group)
        for r in new.get_model("core", "FieldType").objects.filter(tournament_id=t.pk)
    }
    assert rows["1v1"] == ("Soccer 1v1", "soccer")
    assert rows["2v2"] == ("Soccer 2v2", "soccer")
    assert rows["line"] == ("Line", "rescue")
    assert rows["maze"] == ("Maze", "rescue")
    assert rows["line-own"] == ("Track", "soccer")
    assert rows["arena"] == ("Maze (own)", "rescue")
    assert new.get_model("core", "Field").objects.get(pk=field.pk).table_type == "line-own"
    assert new.get_model("core", "League").objects.get(pk=league.pk).table_type == "line-own"

    back = _migrate(BEFORE)
    assert back.get_model("core", "FieldType").objects.filter(tournament_id=t.pk).count() == 6
