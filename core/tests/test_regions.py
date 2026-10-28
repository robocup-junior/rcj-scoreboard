from django_countries import countries

from core.regions import RCJ_REGIONS, REGIONS


def test_region_slugs_and_names_are_unique_and_countries_valid():
    assert len(REGIONS) == len({region.name for region in RCJ_REGIONS}) == len(RCJ_REGIONS)
    codes = [code for region in RCJ_REGIONS for code in region.country_codes]
    assert all(code in countries for code in codes)
