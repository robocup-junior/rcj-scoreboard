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


@pytest.mark.sweep
@pytest.mark.django_db
def test_match_labels_prefer_the_team_name():
    from soccer.tests.factories import MatchFactory

    match = MatchFactory(home_placeholder="", away_team=None, away_placeholder="Winner of IR#1:SF1")
    assert (match.home_label, match.away_label) == (match.home_team.name, "Winner SF1")
