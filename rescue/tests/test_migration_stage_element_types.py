"""``rescue.0005``: every Line or Maze stage gets its own copy of its tournament's element types
(the library's when the tournament has none), maps name their own stage's copies, and the migration
goes back to one set per tournament.

It runs with rows on PostgreSQL in real transactions (``transaction=True``), so the fill and the
schema steps after it meet as they do on a deploy. It is slow: it takes the schema back to ``0004``
and forward again."""

import importlib

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from core.tests.factories import StageFactory, TournamentFactory
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_LINE
from rescue.elements import library
from rescue.tests.factories import RescueMapFactory
from rescue.tests.views_helpers import _rescue_league

pytestmark = pytest.mark.django_db(transaction=True)

BEFORE = [("rescue", "0004_stage_tile_copies")]
NAME = "rescue.0005_stage_element_types"


def migrate(targets):
    MigrationExecutor(connection).migrate(targets)
    return MigrationExecutor(connection).loader.project_state(targets).apps


def test_each_stage_gets_its_own_copies_maps_follow_and_it_goes_back():
    migration = importlib.import_module("rescue.migrations.0005_stage_element_types")
    frozen = migration.content_hash
    latest = [("rescue", MigrationExecutor(connection).loader.graph.leaf_nodes("rescue")[0][1])]
    library.LIBRARY.load_bundled()
    one, empty = TournamentFactory(), TournamentFactory()
    line = _rescue_league(one, abbrev="RL")
    first = StageFactory(league=line, league_app=RESCUE_APP_LABEL, stage_type="line", order=1)
    second = StageFactory(league=line, league_app=RESCUE_APP_LABEL, stage_type="line", order=2)
    bare = StageFactory(
        league=_rescue_league(empty, abbrev="RL"),
        league_app=RESCUE_APP_LABEL,
        stage_type=RESCUE_STAGE_TYPE_LINE,
    )
    maps = [RescueMapFactory(stage=first), RescueMapFactory(stage=second)]
    try:
        old = migrate(BEFORE)
        Type = old.get_model("rescue", "RescueElementType")
        Map = old.get_model("rescue", "RescueMap")
        Type.objects.filter(tournament__isnull=False).delete()  # what reversing left: start clean
        site = {r.name: r for r in Type.objects.filter(tournament=None, league="line")}
        ramp, seesaw = site["Ramp"], site["Seesaw"]

        def mine(row, tournament=one, **change):
            doc = {**row.document, **change}
            return Type.objects.create(
                tournament_id=tournament.pk,
                source_id=row.pk if row.tournament_id is None else None,
                league=doc["league"],
                group=doc["group"],
                name=doc["name"],
                document=doc,
            )

        kept_ramp = mine(ramp)
        mine(seesaw, colour="#123456")  # edited here
        mine(ramp, id="ramp-2", name="Ramp (2)")  # a second copy of one library type
        own = mine(ramp, id="own", name="Own", group="Mine")
        Type.objects.filter(pk=own.pk).update(source_id=None)  # made here
        bump = site["Speed bump"]
        mine(bump, id="bump-own", name="Speed bump", group=bump.group)  # the host's own
        Type.objects.filter(name="Speed bump", tournament_id=one.pk).update(source_id=None)
        mine(bump, name="Speed bump (2)")  # a copy that was given a free name
        maze = next(iter(Type.objects.filter(tournament=None, league="maze")))
        mine(maze)  # a league the tournament has no stage for
        for m, row in zip(maps, (kept_ramp, kept_ramp), strict=True):
            Map.objects.filter(pk=m.pk).update(
                definition={"types": [{"id": "ramp", "source": f"tournament:{row.pk}"}]}
            )

        new = migrate(latest)
        Type = new.get_model("rescue", "RescueElementType")
        Map = new.get_model("rescue", "RescueMap")
        for stage in (first, second):
            got = {r.name: r for r in Type.objects.filter(stage_id=stage.pk)}
            assert set(got) == {"Ramp", "Seesaw", "Ramp (2)", "Own", "Speed bump", "Speed bump (2)"}
            assert got["Ramp"].source_id == ramp.pk and not got["Ramp"].edited
            assert got["Ramp"].source_hash == frozen(ramp.document)
            assert got["Seesaw"].source_id == seesaw.pk and got["Seesaw"].edited
            assert got["Seesaw"].source_hash == ""  # older than its row, so the row reads as newer
            assert got["Ramp (2)"].source_id is None and got["Own"].source_id is None
            renamed = got["Speed bump (2)"]  # a name made free is no edit
            assert renamed.source_id == bump.pk and not renamed.edited
            assert renamed.source_hash == frozen(bump.document)
        assert not Type.objects.filter(league="maze", stage__isnull=False).exists()
        for m, stage in zip(maps, (first, second), strict=True):
            copy = Type.objects.get(stage_id=stage.pk, name="Ramp")
            assert Map.objects.get(pk=m.pk).definition["types"][0]["source"] == f"stage:{copy.pk}"
        # a stage whose tournament had no copies gets the library's, as given
        fresh = Type.objects.filter(stage_id=bare.pk)
        assert fresh.count() == Type.objects.filter(stage__isnull=True, league="line").count()
        assert all(r.source_id and not r.edited and r.source_hash for r in fresh)
        for t in (one, empty):
            entry = LogEntry.objects.get(
                additional_data__migration=NAME, additional_data__tournament_id=t.pk
            )
            assert "element types" in entry.changes
        dropped = LogEntry.objects.get(
            additional_data__migration=NAME, additional_data__tournament_id=one.pk
        ).changes["element types"][1]
        assert dropped.endswith("1 types of a league with no stage dropped")  # its Maze type

        back = migrate(BEFORE)
        Type, Map = (
            back.get_model("rescue", "RescueElementType"),
            back.get_model("rescue", "RescueMap"),
        )
        names = Type.objects.filter(tournament_id=one.pk).values_list("name", flat=True)
        assert sorted(names) == [
            "Own",
            "Ramp",
            "Ramp (2)",
            "Seesaw",
            "Speed bump",
            "Speed bump (2)",
        ]  # one set, the two stages merged
        pointed = {Map.objects.get(pk=m.pk).definition["types"][0]["source"] for m in maps}
        (only,) = pointed
        assert only == f"tournament:{Type.objects.get(tournament_id=one.pk, name='Ramp').pk}"
        assert Type.objects.filter(tournament_id=empty.pk).count() == fresh.count()
    finally:
        migrate(latest)


def test_a_site_that_never_loaded_the_library_gets_it_made_and_every_stage_copies():
    migration = importlib.import_module("rescue.migrations.0005_stage_element_types")
    latest = [("rescue", MigrationExecutor(connection).loader.graph.leaf_nodes("rescue")[0][1])]
    tournament = TournamentFactory()
    stage = StageFactory(
        league=_rescue_league(tournament, abbrev="RL"),
        league_app=RESCUE_APP_LABEL,
        stage_type=RESCUE_STAGE_TYPE_LINE,
    )
    try:
        old = migrate(BEFORE)
        Type = old.get_model("rescue", "RescueElementType")
        Type.objects.all().delete()  # no library, no copies
        new = migrate(latest)
        Type = new.get_model("rescue", "RescueElementType")
        library_rows = Type.objects.filter(stage__isnull=True, league="line")
        assert library_rows.count() == len(migration.SEEDS["line"])
        assert not Type.objects.filter(stage__isnull=True, league="maze").exists()  # no maze stage
        copies = Type.objects.filter(stage_id=stage.pk)
        assert copies.count() == library_rows.count()
        assert all(c.source_id and not c.edited and c.source_hash for c in copies)
        back = migrate(BEFORE)  # the library rows stay, the stage's copies become the tournament's
        Type = back.get_model("rescue", "RescueElementType")
        assert Type.objects.filter(tournament_id=tournament.pk).count() == copies.count()
        assert Type.objects.filter(tournament__isnull=True, league="line").count() == len(
            migration.SEEDS["line"]
        )
    finally:
        migrate(latest)
