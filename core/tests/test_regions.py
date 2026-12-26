import pytest

from core import regions


@pytest.mark.parametrize(
    ("legacy", "canonical"),
    [
        ("Asia/Calcutta", "Asia/Kolkata"),
        ("America/Buenos_Aires", "America/Argentina/Buenos_Aires"),
        ("US/Eastern", "America/New_York"),
        ("Asia/Kolkata", "Asia/Kolkata"),
        ("Not/AZone", "Not/AZone"),
    ],
)
def test_canonical_timezone(legacy, canonical):
    assert regions.canonical_timezone(legacy) == canonical
