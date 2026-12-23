import pytest

from core.rule_graph import fields as graph_fields
from core.rule_graph import model
from core.rule_graph.catalogue import NODE_TYPES
from core.rule_graph.fields import current_values, fields_for, link_fields, read_settings
from core.rule_graph.units import INT_MAX
from rescue.tests.graph_builder import new_node, one_list


def _read(node, values):
    return read_settings(node, values)


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("typed", "stored"),
    [("1.40", "1.4"), ("5", "5"), ("0.05", "0.05"), ("-2,50", "-2.5"), (7, "7")],
)
def test_a_number_is_stored_as_normalised_decimal_text(typed, stored):
    node = new_node("number", "n")
    item, errors = _read(node, {"label": "x", "value": typed})
    assert errors == {} and item["settings"]["value"] == stored


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("typed", "sentence"),
    [
        ("x", "not a number"),
        ("1.1234567", "more than 6 decimals"),
        ("", "Enter a number"),
        (True, "not a number"),
    ],
)
def test_a_bad_number_is_refused_at_its_own_field(typed, sentence):
    node = new_node("number", "n")
    node["settings"]["value"] = "3"
    item, errors = _read(node, {"value": typed})
    assert list(errors) == ["value"] and sentence in errors["value"]
    assert item["settings"]["value"] == "3"


@pytest.mark.sweep
def test_the_compare_op_is_one_of_the_five_choices():
    node = new_node("compare", "c")
    op = next(f for f in fields_for(node) if f.key == "op")
    assert [c[0] for c in op.choices] == ["gt", "gte", "lt", "lte", "eq"]
    assert _read(node, {"op": "lte"})[0]["settings"]["op"] == "lte"
    assert "op" in _read(node, {"op": "above"})[1]
    assert "op" in _read(node, {"op": ["gt"]})[1]


def test_lookup_rows_are_numbers_added_and_removed_with_at_least_one():
    node = new_node("lookup", "lk")
    node["settings"]["values"] = [5, "3", "1.5"]
    assert current_values(node)["values"] == [
        {"value": "5"},
        {"value": "3"},
        {"value": "1.5"},
    ]
    item, errors = read_settings(
        node, {"values": [{"value": "5"}, {"value": "2.50"}, {"value": "0"}]}
    )
    assert errors == {} and item["settings"]["values"] == [5, "2.5", 0]
    item, errors = read_settings(node, {"values": [{"value": "9"}]})
    assert errors == {} and item["settings"]["values"] == [9]
    for rows in ([], [{"value": "x"}], [{"value": ""}]):
        assert "values" in read_settings(node, {"values": rows})[1]
    assert "at least one" in read_settings(node, {"values": []})[1]["values"]
    assert "Row 2" in read_settings(node, {"values": [{"value": "1"}, {"value": "y"}]})[1]["values"]


def test_a_list_field_rows_with_choice_options_become_stored_fields():
    node = new_node("list", "l")
    rows = [
        {"key": "tiles", "label": "Tiles", "kind": "number", "min": "", "max": ""},
        {"key": "lop", "label": "", "kind": "count", "min": "0", "max": "3"},
        {
            "key": "zone",
            "label": "Put in",
            "kind": "choice",
            "options": [{"key": "green", "label": "Green zone"}, {"key": "red", "label": ""}],
        },
    ]
    item, errors = read_settings(node, {"fields": rows})
    assert errors == {}
    assert item["settings"]["fields"] == [
        {"key": "tiles", "label": "Tiles", "kind": "number"},
        {"key": "lop", "kind": "count", "min": 0, "max": 3},
        {
            "key": "zone",
            "label": "Put in",
            "kind": "choice",
            "options": [{"key": "green", "label": "Green zone"}, {"key": "red"}],
        },
    ]
    node["settings"] = item["settings"]
    assert [r["key"] for r in current_values(node)["fields"]] == ["tiles", "lop", "zone"]
    assert current_values(node)["fields"][2]["options"][1] == {"key": "red", "label": ""}
    # options of a field that is not a choice are neither asked for nor kept
    stray = [{"key": "a", "kind": "tick", "options": [{"key": "", "label": ""}]}]
    assert read_settings(node, {"fields": stray})[0]["settings"]["fields"] == [
        {"key": "a", "kind": "tick"}
    ]


@pytest.mark.parametrize(
    ("rows", "sentence"),
    [
        ([{"key": "a", "kind": "tick"}, {"key": "a", "kind": "count"}], "twice"),
        ([{"key": "", "kind": "tick"}], "needs a key"),
        ([{"key": "a", "kind": "wat"}], "Choose one"),
        ([{"key": "a", "kind": "choice", "options": []}], "at least one option"),
        ([{"key": "a", "kind": "choice", "options": [{"key": "x"}, {"key": "x"}]}], "twice"),
        ([{"key": "a", "kind": "count", "min": "1.5"}], "whole number"),
    ],
)
def test_list_field_rows_are_validated_at_the_fields_field(rows, sentence):
    node = new_node("list", "l")
    errors = _read(node, {"fields": rows})[1]
    assert list(errors) == ["fields"] and sentence in errors["fields"]


@pytest.mark.sweep
def test_unknown_settings_keys_and_unknown_keys_of_a_list_field_survive_an_edit():
    node = new_node("capped", "c")
    node["settings"]["future"] = {"a": 1}
    item, errors = _read(node, {"label": "Tries", "max": "4"})
    assert errors == {}
    assert item["settings"] == {"max": 4, "future": {"a": 1}} and item["label"] == "Tries"
    node = new_node("list", "l")
    node["settings"]["fields"] = [{"key": "a", "kind": "tick", "future": 1}]
    rows = [{"key": "a", "label": "A", "kind": "tick"}]
    assert _read(node, {"fields": rows})[0]["settings"]["fields"] == [
        {"key": "a", "kind": "tick", "label": "A", "future": 1}
    ]


def test_a_capped_count_needs_a_highest_of_at_least_one_and_a_count_may_leave_both_empty():
    node = new_node("capped", "c")
    assert "at least 1" in _read(node, {"max": "0"})[1]["max"]
    assert "whole number" in _read(node, {"max": "2.5"})[1]["max"]
    count = new_node("count", "n")
    item, errors = _read(count, {"min": "", "max": ""})
    assert errors == {} and item["settings"] == {"min": None, "max": None}
    assert _read(new_node("time", "t"), {"limit": ""})[0]["settings"]["limit"] is None


def test_the_rest_have_only_a_name_and_no_field_edits_binds():
    judging = {t for t, spec in NODE_TYPES.items() if "line" in spec.scopes}
    named_only = judging - {
        "count", "capped", "time", "list", "number", "compare", "lookup", "round",
    }  # fmt: skip
    for type_ in judging:
        node = new_node(type_, "n")
        keys = [f.key for f in fields_for(node)]
        assert keys[0] == "label" and "binds" not in keys
        assert (keys == ["label"]) == (type_ in named_only)
    node = new_node("tick", "t")
    node["binds"] = "line.exit"
    item, _ = _read(node, {"label": "Exit", "binds": ""})
    assert "binds" not in item and node["binds"] == "line.exit"
    assert _read(node, {"label": ""})[1] == {"label": "Give it a name."}


def test_a_link_has_only_a_name_and_an_old_cap_survives_an_edit():
    link = {"id": "l", "type": "number", "from": {}, "to": {}, "settings": {"cap": 8}}
    assert [f.key for f in link_fields(link)] == ["label"]
    item, errors = read_settings(link, {"label": "m"})
    assert errors == {} and item["settings"] == {"label": "m", "cap": 8}
    assert (
        "label"
        not in read_settings({**link, "settings": {"label": "m"}}, {"label": ""})[0]["settings"]
    )


@pytest.mark.parametrize(
    "settings",
    [
        None,
        [],
        "x",
        {"values": "x"},
        {"values": [None, [], {}]},
        {"fields": [1, None, {"options": 3}]},
    ],
)
def test_garbled_stored_settings_never_raise(settings):
    for type_ in ("number", "lookup", "list", "compare", "count"):
        node = {"id": "n", "type": type_, "label": "x", "settings": settings}
        current_values(node)
        read_settings(node, {"label": "y"})
        read_settings(node, {"values": [{"value": "1"}], "fields": [], "value": "2", "op": "gt"})


def _int_field():
    return type("F", (), {"nullable": False, "kind": "int"})()


@pytest.mark.sweep
def test_a_whole_number_padded_with_thousands_of_zeros_is_read_by_its_digits():
    assert graph_fields._read_int("0" * 5000 + "5", _int_field()) == 5
    assert graph_fields._read_int("-" + "0" * 5000 + "5", _int_field()) == -5
    assert graph_fields._read_int("0" * 5000, _int_field()) == 0


@pytest.mark.sweep
def test_a_long_number_behind_thousands_of_zeros_is_refused_with_the_size_sentence():
    with pytest.raises(ValueError, match=str(INT_MAX)):
        graph_fields._read_int("0" * 5000 + "9" * 400, _int_field())


HUGE = 10**400


def test_a_list_field_row_refuses_a_bound_above_int_max_at_the_rows():
    b = one_list({"key": "f", "kind": "count"})
    row = {"key": "f", "label": "F", "kind": "count", "min": None, "max": str(HUGE), "options": []}
    _item, errors = read_settings(model.node(b.graph, "l"), {"fields": [row]})
    assert "Row 1" in errors["fields"] and str(INT_MAX) in errors["fields"]
