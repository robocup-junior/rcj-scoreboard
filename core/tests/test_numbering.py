from core.numbering import natural_name_key


def test_natural_name_key_sorts_numbers_as_numbers():
    names = ["Table 10", "Table 2", "table 1", "Tisch 7", "Table 2b"]
    assert sorted(names, key=natural_name_key) == [
        "table 1",
        "Table 2",
        "Table 2b",
        "Table 10",
        "Tisch 7",
    ]
