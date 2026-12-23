"""The one-line note on the pages that set hours (P-S14, SLICE-3 c)."""

import pytest
from django.urls import reverse

from core.setup import wizard
from core.tests.factories import LeagueFactory

pytestmark = pytest.mark.django_db

NOTE = "Hours never prevent scheduling outside them; you can always override."


def test_the_note_is_on_the_pages_that_set_hours_once(host_client, tournament, client_for):
    wizard.enable(tournament)
    wizard.go(tournament, wizard.Position("breaks"))
    league = LeagueFactory(tournament=tournament, abbrev="SV")
    for name, kwargs in (("locations", {}), ("league_edit", {"abbrev": league.abbrev})):
        url = reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})
        assert host_client.get(url).content.decode().count(NOTE) == 1, name
    assert client_for("region_admin").get("/tournaments/new/").content.decode().count(NOTE) == 1
