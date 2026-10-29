from core.numbering import natural_name_key
from core.tests.factories import FieldFactory


def test_natural_name_key_sorts_numbers_as_numbers():
    names = ["Table 10", "Table 2", "table 1", "Tisch 7", "Table 2b"]
    assert sorted(names, key=natural_name_key) == [
        "table 1",
        "Table 2",
        "Table 2b",
        "Table 10",
        "Tisch 7",
    ]


def test_natural_name_key_accepts_objects_with_a_name():
    assert natural_name_key(FieldFactory.build(name="Table 3")) == natural_name_key("Table 3")


def test_rescue_still_exports_the_same_key():
    from rescue.workflow import natural_name_key as rescue_key

    assert rescue_key is natural_name_key
