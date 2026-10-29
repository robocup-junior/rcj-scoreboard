import pytest

from soccer.fixtures.labels import humanize_placeholder


@pytest.mark.parametrize(
    ("raw", "label"),
    [
        ("Winner of IR#3:SF1", "Winner SF1"),
        ("Runner-up of IR#3:SF2", "Loser SF2"),
        ("", "TBD"),
        ("Winner A", "Winner A"),
    ],
)
def test_humanize_placeholder(raw, label):
    assert humanize_placeholder(raw) == label


@pytest.mark.django_db
def test_match_labels_prefer_the_team_name():
    from soccer.tests.factories import MatchFactory

    match = MatchFactory(home_placeholder="", away_team=None, away_placeholder="Winner of IR#1:SF1")
    assert (match.home_label, match.away_label) == (match.home_team.name, "Winner SF1")
