import pytest

from core.audit import audit_context, site_entries
from core.models import RegionAdmin
from core.tests import factories

pytestmark = pytest.mark.django_db


def test_site_entries_stay_off_every_tournament_activity(host_client, tournament):
    from django.urls import reverse

    with audit_context(additional_data={"operation": "x"}):
        RegionAdmin.objects.create(user=factories.UserFactory(), region=tournament.region)
    entry = site_entries().get(content_type__model="regionadmin")
    assert entry.additional_data["operation"] == "x"  # markers still apply
    # The Activity page and its CSV read one tournament's entries only.
    response = host_client.get(reverse("tournament:activity", kwargs={"slug": tournament.slug}))
    assert entry not in [row["entry"] for row in response.context["rows"]]
    assert not site_entries().filter(additional_data__has_key="tournament_id").exists()
