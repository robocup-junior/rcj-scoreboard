import pytest

from soccer.fixtures.labels import humanize_placeholder


@pytest.mark.parametrize(
    ("raw", "label"),
    [
        ("Winner of IR#3:SF1", "Winner SF1"),
        ("Runner-up of IR#3:SF2", "Loser SF2"),
        ("Winner of IR#2:QF4", "Winner QF4"),
        ("Winner of IR#2:F", "Winner F"),
        ("Runner-up of IR#2:PO", "Loser PO"),
        ("Runner-up of IR#2:3RD", "Loser 3RD"),
        ("Winner of IR#2:R16:3", "Winner R16 #3"),
        ("Runner-up of IR#12:R16:3", "Loser R16 #3"),
        ("Winner of IR#2:R32:1", "Winner R32 #1"),
        ("Winner of IR#2:R64:32", "Winner R64 #32"),
        ("", "TBD"),
        ("Winner A", "Winner A"),
    ],
)
def test_humanize_placeholder(raw, label):
    assert humanize_placeholder(raw) == label
