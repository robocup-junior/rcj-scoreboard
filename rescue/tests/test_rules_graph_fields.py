from rescue.rules.graph import model
from rescue.rules.graph.catalogue import NODE_TYPES, new_node
from rescue.rules.graph.fields import fields_for, link_fields, read_settings

LIST_FIELDS = [
    {"key": "type", "label": "Type", "kind": "choice"},
    {"key": "tile", "label": "Tile", "kind": "choice"},
    {"key": "scored", "label": "Scored", "kind": "tick"},
    {"key": "kits", "label": "Kits", "kind": "capped"},
]


def _graph(*nodes, links=()):
    return {
        "format": model.FORMAT,
        "version": 1,
        "league": "maze",
        "nodes": list(nodes),
        "links": list(links),
    }


def _table_graph(**settings):
    source = new_node("list", "in")
    source["settings"]["fields"] = LIST_FIELDS
    table = new_node("table", "t")
    table["settings"].update(settings)
    link = {
        "id": "l",
        "type": "list",
        "from": {"node": "in", "port": "rows"},
        "to": {"node": "t", "port": "rows"},
    }
    return table, _graph(source, table, links=[link])


def test_a_factor_typed_as_1_35_is_stored_as_1350_milli_and_four_decimals_are_refused_at_its_field():
    node = new_node("factorConst", "f")
    graph = _graph(node)
    item, errors = read_settings(node, graph, {"label": "x", "factorMilli": "1.35"})
    assert errors == {} and item["settings"]["factorMilli"] == 1350
    _, errors = read_settings(node, graph, {"factorMilli": "1.3501"})
    assert "3 decimals" in errors["factorMilli"]


def test_unknown_settings_keys_survive_an_edit():
    node = new_node("fixed", "f")
    node["settings"]["future"] = {"a": 1}
    item, errors = read_settings(node, _graph(node), {"label": "Fixed", "points": "7"})
    assert errors == {}
    assert item["settings"] == {"points": 7, "future": {"a": 1}} and item["label"] == "Fixed"


def test_a_table_lookup_only_shows_the_fields_of_its_kind():
    table, graph = _table_graph()
    shows = {f.key: f.shows for f in fields_for(table, graph) if f.shows}
    assert shows["tableMap"] == {"lookup": ["category"]}
    assert shows["tableQty"] == {"lookup": ["quantity"]}
    assert shows["tilesField"] == {"lookup": ["perTile"]}
    # a hidden field's value is ignored, not validated
    _, errors = read_settings(
        table, graph, {"lookup": "attempt", "tilesField": "nope", "tableList": [{"points": "5"}]}
    )
    assert errors == {}


def test_a_floor_needs_a_whole_number():
    node = new_node("floor", "f")
    graph = _graph(node)
    assert "whole number" in read_settings(node, graph, {"value": "2.5"})[1]["value"]
    assert "number" in read_settings(node, graph, {"value": ""})[1]["value"]
    assert read_settings(node, graph, {"value": "-3"})[0]["settings"]["value"] == -3


def test_a_duplicate_table_key_is_refused_at_the_table():
    table, graph = _table_graph()
    rows = [{"key": "letter|linear", "points": "5"}, {"key": "letter|linear", "points": "6"}]
    _, errors = read_settings(table, graph, {"lookup": "category", "tableMap": rows})
    assert "twice" in errors["tableMap"]
    item, errors = read_settings(
        table, graph, {"lookup": "category", "tableMap": rows[:1], "by": [{"field": "type"}]}
    )
    assert errors == {} and item["settings"]["table"] == {"letter|linear": 5}
    _, errors = read_settings(table, graph, {"lookup": "category", "by": [{"field": "gone"}]})
    assert "by" in errors


def test_no_field_edits_binds_and_no_node_has_a_screen_field():
    for type_ in NODE_TYPES:
        node = new_node(type_, "n")
        keys = {f.key for f in fields_for(node, _graph(node))}
        assert keys.isdisjoint({"binds", "screen", "group", "help", "state", "order"})
        assert next(iter(fields_for(node, _graph(node)))).key == "label"
    node = new_node("tick", "t")
    node["binds"] = "line.exit"
    item, _ = read_settings(node, _graph(node), {"label": "Exit", "binds": ""})
    assert "binds" not in item


def test_link_cap_must_be_a_positive_whole_number_and_only_on_points_and_count_links():
    graph = _graph()
    pts = {"id": "l", "type": "points", "from": {}, "to": {}}
    assert [f.key for f in link_fields(pts, graph)] == ["label", "cap"]
    assert [f.key for f in link_fields({**pts, "type": "yesno"}, graph)] == ["label"]
    for bad in ("0", "-1", "2.5", "x"):
        assert "cap" in read_settings(pts, graph, {"cap": bad})[1]
    item, errors = read_settings(pts, graph, {"label": "m", "cap": "8"})
    assert errors == {} and item["settings"] == {"label": "m", "cap": 8}
    assert (
        "cap"
        not in read_settings({**pts, "settings": {"cap": 8}}, graph, {"cap": ""})[0]["settings"]
    )


def test_the_editor_offers_no_map_item_settings():
    graph = _graph()
    for kind in ("ticks", "list"):
        keys = {f.key for f in fields_for(new_node(kind, "n"), graph)}
        assert not keys & {"mapItem", "rowsFrom", "rowsWhat"}
    ticks = {f.key for f in fields_for(new_node("ticks", "n"), graph)}
    assert ticks == {"label", "countAs", "perRun"}
    columns = next(f for f in fields_for(new_node("list", "n"), graph) if f.key == "fields").columns
    assert "by" not in {c.key for c in columns}
