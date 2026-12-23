import pytest

from core.ids import parse_pk

pytestmark = pytest.mark.sweep


@pytest.mark.parametrize("value", ["²", "٣", "1²", "", None, "-1", "1.5", " ", "9" * 19, "abc"])
def test_parse_pk_refuses_what_int_or_the_orm_would_reject(value):
    assert parse_pk(value) is None


@pytest.mark.parametrize("value, expected", [("7", 7), (" 12 ", 12), ("0", 0), (5, 5)])
def test_parse_pk_reads_plain_ascii_digits(value, expected):
    assert parse_pk(value) == expected
