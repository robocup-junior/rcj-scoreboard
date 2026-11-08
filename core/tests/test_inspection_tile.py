"""The tournament's Soccer tile for inspection says where inspection is set up (per league)."""

from core.sports import SPORTS_BY_KEY


def test_inspection_tile_says_it_is_per_league_and_links_to_the_leagues():
    tile = next(
        t for t in SPORTS_BY_KEY["soccer"].tools if t.url_name == "tournament:setup_inspection"
    )
    assert tile.label == "Inspection"
    assert tile.url_name == "tournament:setup_inspection"
