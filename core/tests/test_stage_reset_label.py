"""The Fixtures action that fills a stage from its source is named by what it does (#374)."""

from soccer.services.stage_source import reset_label


def test_empty_stage_adds_all_teams_from_the_source():
    assert reset_label("Round 1", 4, filled=False) == "Add all 4 teams from Round 1"


def test_filled_stage_replaces_with_the_top_n_from_the_source():
    assert reset_label("Round 1", 4, filled=True) == ("Replace teams with the top 4 from Round 1…")


def test_league_source_only_adds_missing_teams_once_filled():
    assert reset_label("SIR", 12, filled=True, league_source=True) == (
        "Add missing teams from SIR…"
    )
    assert reset_label("SIR", 12, filled=False, league_source=True) == ("Add all 12 teams from SIR")


def test_unknown_count_keeps_the_label_honest():
    assert reset_label("Round 1", None, filled=False) == "Add teams from Round 1"
    assert reset_label("Round 1", None, filled=True) == "Replace teams from Round 1…"
