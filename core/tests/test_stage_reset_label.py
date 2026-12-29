"""The Fixtures action that fills a stage from its source is named by what it does (#374)."""

from soccer.services.stage_source import reset_label


def test_unknown_count_keeps_the_label_honest():
    assert reset_label("Round 1", None, filled=False) == "Add teams from Round 1"
    assert reset_label("Round 1", None, filled=True) == "Replace teams from Round 1…"
