from io import StringIO

import pytest
from django.core.management import call_command

from core.management.commands.seed_rcj_regions import RCJ_REGIONS
from core.models import Region
from core.tests.factories import RegionFactory

pytestmark = pytest.mark.django_db


def _seed():
    out = StringIO()
    call_command("seed_rcj_regions", stdout=out)
    return out.getvalue()


def test_seeds_all_regions_and_is_idempotent():
    Region.objects.all().delete()
    assert f"Created {len(RCJ_REGIONS)} of" in _seed()
    assert "Created 0 of" in _seed()
    assert Region.objects.count() == len(RCJ_REGIONS)
    usa = Region.objects.get(slug="usa")
    assert [str(code) for code in usa.country_codes] == ["US"]


def test_skips_regions_matching_slug_name_or_country():
    Region.objects.all().delete()
    RegionFactory(name="United States", slug="usa", country_codes=[])
    RegionFactory(name="Germany", slug="custom-germany", country_codes=[])
    RegionFactory(name="Korea", slug="korea", country_codes=["KR"])

    output = _seed()

    assert f"Created {len(RCJ_REGIONS) - 3} of" in output
    # Existing rows are left as they are, with no near-duplicate next to them.
    assert Region.objects.get(slug="usa").name == "United States"
    assert Region.objects.get(name="Germany").slug == "custom-germany"
    assert not Region.objects.filter(slug="republic-of-korea").exists()
    assert "Skipped Republic of Korea: country KR exists." in output
