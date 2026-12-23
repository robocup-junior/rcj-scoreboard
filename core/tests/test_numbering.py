import pytest

from core.numbering import natural_name_key
from core.tests.factories import FieldFactory

pytestmark = pytest.mark.sweep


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
