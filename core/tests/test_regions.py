import pytest
from django_countries import countries

from core import regions
from core.regions import RCJ_REGIONS, REGIONS, Region, timezone_regions


@pytest.mark.sweep
def test_region_slugs_and_names_are_unique_and_countries_valid():
    assert len(REGIONS) == len({region.name for region in RCJ_REGIONS}) == len(RCJ_REGIONS)
    codes = [code for region in RCJ_REGIONS for code in region.country_codes]
    assert all(code in countries for code in codes)


@pytest.mark.sweep
@pytest.mark.parametrize(
    ("zone", "slugs"),
    [
        ("Europe/Berlin", ["germany"]),
        ("America/Sao_Paulo", ["brazil"]),
        ("America/Indiana/Indianapolis", ["usa"]),
        ("Europe/Amsterdam", ["netherlands"]),
        # Old names some browsers still report, resolved through the tz links.
        ("Asia/Calcutta", ["india"]),
        ("America/Buenos_Aires", ["argentina"]),
    ],
)
def test_zone_suggests_the_region_of_its_country(zone, slugs):
    assert timezone_regions(REGIONS)[zone] == slugs


@pytest.mark.sweep
@pytest.mark.parametrize("zone", ["Europe/London", "Etc/UTC", "UTC", "Mars/Olympus_Mons", ""])
def test_zone_outside_every_region_suggests_nothing(zone):
    assert zone not in timezone_regions(REGIONS)


@pytest.mark.sweep
def test_every_country_region_has_a_zone_and_global_has_none():
    suggested = {slug for slugs in timezone_regions(REGIONS).values() for slug in slugs}
    assert suggested == {region.slug for region in RCJ_REGIONS if region.country_codes}


@pytest.mark.sweep
def test_only_the_given_regions_are_suggested():
    zones = timezone_regions(["global", "austria"])
    assert zones["Europe/Vienna"] == ["austria"]
    assert "Europe/Berlin" not in zones


@pytest.mark.sweep
def test_multi_country_region_matches_each_country(monkeypatch):
    monkeypatch.setitem(REGIONS, "dach", Region("dach", "DACH", ("DE", "AT", "CH")))
    zones = timezone_regions(["germany", "dach"])
    assert zones["Europe/Berlin"] == ["germany", "dach"]
    assert zones["Europe/Zurich"] == ["dach"]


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
