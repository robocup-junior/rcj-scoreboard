import pytest
from django_countries import countries

from core.regions import RCJ_REGIONS, REGIONS, timezone_regions


@pytest.mark.sweep
def test_region_slugs_and_names_are_unique_and_countries_valid():
    assert len(REGIONS) == len({region.name for region in RCJ_REGIONS}) == len(RCJ_REGIONS)
    codes = [code for region in RCJ_REGIONS for code in region.country_codes]
    assert all(code in countries for code in codes)


@pytest.mark.sweep
def test_every_country_region_has_a_zone_and_global_has_none():
    suggested = {slug for slugs in timezone_regions(REGIONS).values() for slug in slugs}
    assert suggested == {region.slug for region in RCJ_REGIONS if region.country_codes}
