"""The tournament's Soccer tile for inspection says where inspection is set up (per league)."""

from core.roles import Cap
from core.sports import SPORTS_BY_KEY


def test_inspection_tile_says_it_is_per_league_and_links_to_the_leagues():
    tile = next(t for t in SPORTS_BY_KEY["soccer"].tools if t.cap == Cap.SOCCER_INSPECT)
    assert tile.label == "Inspection (per league)"
    assert tile.url_name == "tournament:league_list"
