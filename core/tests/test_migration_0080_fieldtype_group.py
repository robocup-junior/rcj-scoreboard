"""core 0080: field types get a group; existing types and soccer fields keep their codes, rescue
fields get Line or Maze from their runs, rooms lose their type; reversible."""

import datetime

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

DAY = datetime.date(2030, 3, 14)
START = datetime.datetime(2030, 3, 14, 10, tzinfo=datetime.UTC)
BEFORE = [("core", "0079_drop_classic_calendar_filters"), ("rescue", "0021_run_version")]
AFTER = [("core", "0080_fieldtype_group")]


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
def test_types_keep_their_codes_and_rescue_fields_get_line_or_maze():
    old = _migrate(BEFORE)
    Tournament = old.get_model("core", "Tournament")
    League = old.get_model("core", "League")
    Stage = old.get_model("core", "Stage")
    Field = old.get_model("core", "Field")
    FieldType = old.get_model("core", "FieldType")
    RescueRun = old.get_model("rescue", "RescueRun")
    t = Tournament.objects.create(
        name="T", slug="t-ft-group", region="germany", start_date=DAY, end_date=DAY
    )
    for i, (code, name) in enumerate((("1v1", "1v1"), ("2v2", "Two on two"), ("arena", "Arena"))):
        FieldType.objects.create(tournament=t, code=code, name=name, order=i * 10)
    soccer = League.objects.create(
        tournament=t, name="S", abbrev="S", order=1, league_type="soccer", table_type="2v2"
    )
    rescue = League.objects.create(
        tournament=t, name="R", abbrev="R", order=2, league_type="rescue"
    )
    line = Stage.objects.create(
        league=rescue, name="L", order=1, league_app="rescue", stage_type="line"
    )
    maze = Stage.objects.create(
        league=rescue, name="M", order=2, league_app="rescue", stage_type="maze"
    )

    def field(name, group, table_type="other"):
        return Field.objects.create(
            tournament=t, name=name, short_name=name, group=group, table_type=table_type
        )

    f1v1, farena = field("Field 1", "soccer", "1v1"), field("Field 2", "soccer", "arena")
    fother = field("Field 3", "soccer")
    rmaze, rmixed, rnone = field("R1", "rescue"), field("R2", "rescue"), field("R3", "rescue")
    room = field("Room", "room")
    for f, stage in ((rmaze, maze), (rmaze, maze), (rmaze, line), (rmixed, line), (rmixed, maze)):
        RescueRun.objects.create(stage=stage, field_id=f.pk, start_time=START)

    new = _migrate(AFTER)
    Field = new.get_model("core", "Field")
    FieldType = new.get_model("core", "FieldType")
    rows = {r.code: (r.name, r.group) for r in FieldType.objects.filter(tournament_id=t.pk)}
    assert rows == {
        "1v1": ("Soccer 1v1", "soccer"),
        "2v2": ("Two on two", "soccer"),  # renamed by the organizers: kept
        "arena": ("Arena", "soccer"),
        "line": ("Line", "rescue"),
        "maze": ("Maze", "rescue"),
    }
    types = dict(Field.objects.filter(tournament_id=t.pk).values_list("pk", "table_type"))
    assert [types[f.pk] for f in (f1v1, farena, fother)] == ["1v1", "arena", "other"]
    assert [types[f.pk] for f in (rmaze, rmixed, rnone)] == ["maze", "line", "line"]
    assert types[room.pk] == ""
    assert new.get_model("core", "League").objects.get(pk=soccer.pk).table_type == "2v2"
    LogEntry = new.get_model("auditlog", "LogEntry")
    assert LogEntry.objects.filter(
        object_pk=str(t.pk), additional_data__migration="core.0080_fieldtype_group"
    ).exists()

    back = _migrate(BEFORE)
    Field = back.get_model("core", "Field")
    FieldType = back.get_model("core", "FieldType")
    assert set(FieldType.objects.filter(tournament_id=t.pk).values_list("code", "name")) == {
        ("1v1", "1v1"),
        ("2v2", "Two on two"),
        ("arena", "Arena"),
    }
    assert Field.objects.get(pk=rmaze.pk).table_type == "other"
    assert Field.objects.get(pk=room.pk).table_type == "other"
    assert Field.objects.get(pk=f1v1.pk).table_type == "1v1"


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("at_leaf")
def test_types_organizers_gave_rescue_fields_become_rescue_types():
    old = _migrate(BEFORE)
    Tournament = old.get_model("core", "Tournament")
    Field = old.get_model("core", "Field")
    FieldType = old.get_model("core", "FieldType")
    t = Tournament.objects.create(
        name="T", slug="t-ft-custom", region="germany", start_date=DAY, end_date=DAY
    )
    for i, (code, name) in enumerate(
        (("1v1", "1v1"), ("2v2", "2v2"), ("maze", "Maze"), ("line", "Line"), ("arena", "Arena"))
    ):
        FieldType.objects.create(tournament=t, code=code, name=name, order=i * 10)

    def field(name, group, table_type):
        return Field.objects.create(
            tournament=t, name=name, short_name=name, group=group, table_type=table_type
        )

    on_maze = field("R1", "rescue", "maze")  # "Maze" only rescue fields use
    on_arena = field("R2", "rescue", "arena")  # a custom type only rescue fields use
    on_line = field("R3", "rescue", "line")  # "Line" is also used by a soccer field
    soccer_line = field("Field 1", "soccer", "line")

    new = _migrate(AFTER)
    Field = new.get_model("core", "Field")
    FieldType = new.get_model("core", "FieldType")
    rows = {r.code: (r.name, r.group) for r in FieldType.objects.filter(tournament_id=t.pk)}
    assert rows == {
        "1v1": ("Soccer 1v1", "soccer"),
        "2v2": ("Soccer 2v2", "soccer"),
        "maze": ("Maze", "rescue"),
        "arena": ("Arena", "rescue"),
        "line": ("Line", "soccer"),
        "line-2": ("Line (rescue)", "rescue"),
    }
    types = dict(Field.objects.filter(tournament_id=t.pk).values_list("pk", "table_type"))
    assert types[on_maze.pk] == "maze" and types[on_arena.pk] == "arena"
    assert types[on_line.pk] == "line-2"  # never a soccer type on a rescue field
    assert types[soccer_line.pk] == "line"
    names = [
        n.casefold()
        for n in FieldType.objects.filter(tournament_id=t.pk).values_list("name", flat=True)
    ]
    assert len(names) == len(set(names))


@pytest.mark.django_db(transaction=True)
@pytest.mark.usefixtures("at_leaf")
def test_a_tournament_without_types_gets_all_four():
    old = _migrate(BEFORE)
    t = old.get_model("core", "Tournament").objects.create(
        name="T", slug="t-ft-none", region="germany", start_date=DAY, end_date=DAY
    )
    old.get_model("core", "FieldType").objects.filter(tournament_id=t.pk).delete()
    new = _migrate(AFTER)
    codes = set(
        new.get_model("core", "FieldType")
        .objects.filter(tournament_id=t.pk)
        .values_list("code", flat=True)
    )
    assert codes == {"1v1", "2v2", "line", "maze"}
