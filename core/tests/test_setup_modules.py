"""The Comms modules wizard step, last (P-S12)."""

import pytest
from django.urls import reverse

from core.setup import setup_templates, wizard
from core.setup.apply_template import apply_template
from core.tests.factories import LeagueFactory, TeamFactory
from soccer.models import Module

pytestmark = pytest.mark.django_db


@pytest.fixture
def started(tournament):
    apply_template(tournament, setup_templates.load("rcj-standard"))
    wizard.enable(tournament, steps={"basics": wizard.DONE})
    return tournament


def _url(tournament):
    return reverse("tournament:setup_modules", kwargs={"slug": tournament.slug})


def test_a_module_is_registered_with_an_optional_team_and_a_duplicate_mac_is_refused(
    host_client, started
):
    """Slow: a started wizard, four posts and three page loads."""

    html = host_client.get(_url(started)).content.decode()
    assert "No soccer league: nothing to register." in html
    assert "Register a module" not in html
    league = LeagueFactory(tournament=started, league_type="soccer")
    team = TeamFactory(league=league)
    response = host_client.post(
        _url(started),
        {"mac_address": "AA:BB:CC:DD:EE:01", "team": team.pk, "label": "Robot 7"},
    )
    assert response.status_code == 302 and response.url == _url(started)
    module = Module.objects.get()
    assert module.team == team and module.label == "Robot 7"
    host_client.post(_url(started), {"mac_address": "AA:BB:CC:DD:EE:02"})
    assert Module.objects.count() == 2
    page = host_client.get(_url(started)).content.decode()
    assert "AA:BB:CC:DD:EE:01" in page and "Robot 7" in page
    response = host_client.post(_url(started), {"mac_address": "aa:bb:cc:dd:ee:01"})
    assert response.status_code == 400 and Module.objects.count() == 2
