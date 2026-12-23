"""The Fixtures action that fills a stage from its source is named by what it does (#374)."""

import pytest

from soccer.services.stage_source import reset_label


@pytest.mark.sweep
def test_empty_stage_adds_all_teams_from_the_source():
    assert reset_label("Round 1", 4, filled=False) == "Add all 4 teams from Round 1"


@pytest.mark.sweep
def test_filled_stage_replaces_with_the_top_n_from_the_source():
    assert reset_label("Round 1", 4, filled=True) == ("Replace teams with the top 4 from Round 1…")


def test_unknown_count_keeps_the_label_honest():
    assert reset_label("Round 1", None, filled=False) == "Add teams from Round 1"
    assert reset_label("Round 1", None, filled=True) == "Replace teams from Round 1…"
