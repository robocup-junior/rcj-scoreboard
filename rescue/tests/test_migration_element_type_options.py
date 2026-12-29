"""``rescue.0011``: stored Maze types get their options, maps' placements name one, a Maze
checkpoint loses "Ends a stretch" and an admin's library type is marked as changed. It runs with
rows and with none."""

import importlib

import pytest
from auditlog.models import LogEntry
from django.db import connection
from django.db.migrations.executor import MigrationExecutor

from rescue.elements import embed
from rescue.elements.schema import BUILTIN_TYPES, content_hash, validate_type
from rescue.elements.seeds import seed_types
from rescue.maps import format as map_format
from rescue.maps import model as map_model
from rescue.maps.rings import rings_state
from rescue.models import RescueElementType, RescueMap
from rescue.tests.factories import RescueMapFactory
from rescue.tests.maze_map_editor_helpers import _maze_stage, maze_document
from rescue.tests.views_helpers import _run_stage

pytestmark = pytest.mark.django_db(transaction=True)

BEFORE = [("rescue", "0009_judge_screens")]
NAME = "rescue.0011_element_type_options"


def migrate(targets):
    MigrationExecutor(connection).migrate(targets)


def old_type(id_):
    """The bundled Maze type as it was stored before."""
    seeds = importlib.import_module("rescue.migrations.0005_stage_element_types").SEEDS["maze"]
    doc = next(d for d in seeds if d["id"] == id_)
    return {**doc, "placement": "fill"} if id_ == "checkpoint" else doc


def test_stored_types_and_placed_elements_move_to_options():
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes("rescue")
    stage = _run_stage()
    ids = ("smiley", "cognitive", "checkpoint", "phi")
    try:
        migrate(BEFORE)
        # what earlier tests loaded: the copies first, so no delete clears a "source"
        RescueElementType.objects.filter(stage__isnull=False).delete()
        RescueElementType.objects.all().delete()
        rows = {
            i: RescueElementType.objects.create(
                league="maze",
                group=old_type(i)["group"],
                name=old_type(i)["name"],
                document=old_type(i),
            )
            for i in ids
        }
        own = {**old_type("psi"), "colour": "#000000"}  # an admin changed it
        edited = RescueElementType.objects.create(
            league="maze", group=own["group"], name=own["name"], document=own
        )
        copy = RescueElementType.objects.create(
            stage=stage,
            source=rows["smiley"],
            source_hash=content_hash_of(old_type("smiley")),
            league="maze",
            group=old_type("smiley")["group"],
            name=old_type("smiley")["name"],
            document=old_type("smiley"),
        )
        placed = [
            ("smiley", {"state": "stable"}),
            ("smiley", {}),
            ("cognitive", {"rings": ["G", "Y", "Y", "Y", "Y"]}),
            ("cognitive", {"rings": ["Y", "Y", "Y", "Y", "K"], "state": "fake"}),
        ]
        map_ = RescueMapFactory(stage=stage)
        map_.definition = {
            "types": [old_type("smiley"), old_type("cognitive"), old_type("checkpoint")],
            "elements": [
                {"id": f"e{n}", "type": t, "tile": [n, 0, 0], "wall": "north", "attrs": a}
                for n, (t, a) in enumerate(placed)
            ],
        }
        map_.save()
        migrate(leaves)

        seeds = seed_types("maze")
        for i, row in rows.items():
            row.refresh_from_db()
            assert (validate_type(row.document), row.edited) == (seeds[i], False), i
        edited.refresh_from_db()
        assert edited.edited and edited.document["options"][0]["values"] == {"state": "stable"}
        copy.refresh_from_db()
        assert copy.source_hash == content_hash(rows["smiley"].document)  # still "not edited"
        definition = RescueMap.objects.get(pk=map_.pk).definition
        assert [(e["option"], "state" in e["attrs"]) for e in definition["elements"]] == [
            ("stable", False),
            ("unharmed", False),
            ("stable", False),
            ("fake", False),
        ]
        assert not definition["types"][2]["effects"]["ends_stretch"]
        entry = LogEntry.objects.get(additional_data__migration=NAME)
        assert entry.changes["element types with options"][1] == "1 types, 1 maps"
    finally:
        migrate(leaves)


def test_a_converted_map_is_what_an_unchanged_save_writes():
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes("rescue")
    stage = _maze_stage()
    try:
        migrate(BEFORE)
        RescueElementType.objects.filter(stage=stage).delete()
        types = []
        for i in ("smiley", "cognitive"):
            row = RescueElementType.objects.create(
                stage=stage,
                league="maze",
                group=old_type(i)["group"],
                name=old_type(i)["name"],
                document=old_type(i),
            )
            types.append({**old_type(i), "source": f"stage:{row.pk}"})
        # a copy the map had not changed, of a type saved since
        types.append({**old_type("checkpoint"), "colour": "#123456", "source": "stage:999999"})
        # as stored before: read() refuses the old checkpoint, so it is not built through it
        doc = maze_document(start=None) | {
            "types": [
                BUILTIN_TYPES["floor_change"],  # read() lists the built-in types first
                *({**t, "hash": content_hash_of(t)} for t in types),
            ],
            "elements": [
                {"id": f"e{x}", "type": t, "tile": [x, 0, 0], "wall": "north", "attrs": a}
                for x, t, a in ((1, "smiley", {"state": "stable"}), (2, "cognitive", {}))
            ],
        }
        map_ = RescueMapFactory(stage=stage, definition=doc, is_finished=True)
        before = RescueMap.objects.get(pk=map_.pk).updated_at
        migrate(leaves)

        map_ = RescueMap.objects.get(pk=map_.pk)
        stored = map_format.read(map_.definition)
        saved = map_model.for_stage(embed.up_to_date(stored, map_.stage, stored=stored), map_.stage)
        assert saved == map_.definition
        assert all(t["hash"] == content_hash(t) for t in stored["types"][1:])
        assert map_.is_finished and map_.updated_at > before
    finally:
        migrate(leaves)


def content_hash_of(doc):
    return importlib.import_module("rescue.migrations.0011_element_type_options").content_hash(doc)


@pytest.mark.django_db(transaction=False)
def test_states_of_a_tournaments_own_rules_keep_what_they_gave():
    migration = importlib.import_module("rescue.migrations.0011_element_type_options")
    listed = {"Harmed", "very bad", "very-bad", "unharmed"}  # keys that read alike
    doc = validate_type(migration.convert_type(old_type("smiley"), listed))
    ids = {o["values"].get("state"): o["id"] for o in doc["options"]}
    assert set(ids) == {"harmed", "stable", "unharmed", "Harmed", "very bad", "very-bad", None}
    assert len(set(ids.values())) == len(ids)
    states = ["very-bad", "very bad", "unharmed", None]
    placed = [
        {"id": f"v{n}", "type": "smiley", "attrs": {"state": s} if s else {}}
        for n, s in enumerate(states)
    ]
    converted = migration.convert_map(
        {"types": [old_type("smiley")], "elements": placed}, {}, listed
    )
    assert [e["option"] for e in converted["elements"]] == [ids[s] for s in states]


def test_the_reverse_gives_the_old_types_and_placements_back():
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes("rescue")
    stage = _run_stage()
    ids = ("smiley", "cognitive", "checkpoint", "phi", "omega")
    old = {i: old_type(i) for i in ids}
    placed = [
        ("smiley", {"state": "stable"}),
        ("smiley", {"state": "unharmed"}),
        ("cognitive", {"rings": ["G", "Y", "Y", "Y", "Y"]}),
        ("cognitive", {"rings": ["Y", "Y", "Y", "Y", "K"], "state": "fake"}),
        ("phi", {}),
        ("omega", {}),
    ]
    definition = {
        "types": [{**old[i], "hash": content_hash_of(old[i])} for i in ids],
        "elements": [
            {"id": f"e{n}", "type": t, "tile": [n, 0, 0], "wall": "north", "attrs": a}
            for n, (t, a) in enumerate(placed)
        ],
    }
    try:
        migrate(BEFORE)
        RescueElementType.objects.filter(stage__isnull=False).delete()
        RescueElementType.objects.all().delete()
        rows = {
            i: RescueElementType.objects.create(
                league="maze", group=old[i]["group"], name=old[i]["name"], document=old[i]
            )
            for i in ids
        }
        copy = RescueElementType.objects.create(
            stage=stage,
            source=rows["smiley"],
            source_hash=content_hash_of(old["smiley"]),
            league="maze",
            group=old["smiley"]["group"],
            name=old["smiley"]["name"],
            document=old["smiley"],
        )
        map_ = RescueMapFactory(stage=stage)
        own = RescueMapFactory(stage=stage)
        for each in (map_, own):
            each.definition = definition
            each.save()
        migrate(leaves)
        # an option of the organizer's own, placed
        own.refresh_from_db()
        smiley = own.definition["types"][0]
        smiley["options"].append(
            {
                "id": "o1",
                "name": "Critical",
                "values": {"state": "harmed"},
                "none": False,
                "icon": {"kind": "text", "value": "C"},
            }
        )
        own.definition["elements"][0].update(option="o1", reset={"option": "o1"})
        own.save()
        migrate(BEFORE)

        for i, row in [*rows.items(), ("smiley", copy)]:
            row.refresh_from_db()
            assert row.document == old[i], i
        assert copy.source_hash == content_hash_of(old["smiley"])
        assert RescueMap.objects.get(pk=map_.pk).definition == definition
        back = RescueMap.objects.get(pk=own.pk).definition
        assert validate_type(back["types"][0]) == {
            **old["smiley"],
            "hash": back["types"][0]["hash"],
        }
        first = back["elements"][0]
        assert first["attrs"] == {"state": "harmed"} and not {"option", "reset"} & set(first)
        assert LogEntry.objects.filter(additional_data__migration=NAME).count() == 2
    finally:
        migrate(leaves)


@pytest.mark.django_db(transaction=False)
def test_a_placement_of_an_any_victim_type_keeps_its_victim_type_both_ways():
    migration = importlib.import_module("rescue.migrations.0011_element_type_options")
    any_type = {**old_type("smiley"), "link": {"input": "in_victims", "values": {}}}
    elements = [
        {"id": f"v{n}", "type": "smiley", "attrs": {"type": t, "state": "harmed"}}
        for n, t in enumerate(("smiley", "cognitive", "smiley"))
    ]
    converted = migration.convert_map({"types": [any_type], "elements": elements}, {})
    new = validate_type(converted["types"][0])
    given = {o["id"]: o["values"] for o in new["options"]}
    assert [given[e["option"]] for e in converted["elements"]] == [
        {"state": "harmed", "type": e["attrs"]["type"]} for e in elements
    ]
    back = migration.restore_map(converted, {})
    assert [e["attrs"] for e in back["elements"]] == [e["attrs"] for e in elements]


@pytest.mark.django_db(transaction=False)
def test_the_reverse_draws_rings_that_give_what_an_edited_option_gave():
    migration = importlib.import_module("rescue.migrations.0011_element_type_options")
    new = migration.convert_type(old_type("cognitive"))
    harmed, _stable, unharmed, _fake = new["options"]
    harmed["values"], unharmed["none"] = {"state": "stable"}, True
    stale = {"rings": ["B", "Y", "Y", "Y", "Y"], "state": "fake"}
    elements = [
        {"id": o["id"], "type": "cognitive", "attrs": dict(stale), "option": o["id"]}
        for o in (harmed, unharmed)
    ]
    back = migration.restore_map({"types": [new], "elements": elements}, {})
    rule = old_type("cognitive")["fields"][0]["rings"]
    first, second = (e["attrs"] for e in back["elements"])
    assert rings_state(first["rings"], rule) == "stable" and "state" not in first
    assert rings_state(second["rings"], rule) == second["state"] == "fake"


def test_it_runs_on_an_empty_database():
    leaves = MigrationExecutor(connection).loader.graph.leaf_nodes("rescue")
    try:
        migrate(BEFORE)
        migrate(leaves)
        migrate(BEFORE)
        migrate(leaves)
        assert not LogEntry.objects.filter(additional_data__migration=NAME).exists()
    finally:
        migrate(leaves)
