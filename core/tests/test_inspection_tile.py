"""The Soccer and Rescue tools list the inspection hub, opened for their own sport."""

import pytest

from core.sports import SPORTS_BY_KEY


@pytest.mark.parametrize("sport", ["soccer", "rescue"])
def test_inspection_tool_opens_the_hub_for_its_sport(sport):
    tile = next(t for t in SPORTS_BY_KEY[sport].tools if t.url_name == "inspection:hub")
    assert tile.label == "Inspection"
    assert tile.query == f"?sport={sport}"
