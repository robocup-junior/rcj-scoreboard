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


def test_the_step_is_last_after_reminders():
    keys = [s.key for s in wizard.STEPS]
    assert wizard.LAST == "modules" and keys[-2] == "remind"
    assert wizard.step_for_page("tournament:setup_modules") == "modules"


def test_blob_is_always_shown_with_a_client_side_hide(host_client, started):
    LeagueFactory(tournament=started, league_type="soccer")
    html = host_client.get(_url(started)).content.decode()
    assert "data-modules-blob" in html and "Hide for this visit" in html
    assert "parts" not in html.split("data-modules-blob", 1)[1].split("</div>", 1)[0]
    # Nothing is stored: the blob is there on the next visit.
    assert "data-modules-blob" in host_client.get(_url(started)).content.decode()


def test_table_columns_and_no_type_column(host_client, started):
    LeagueFactory(tournament=started, league_type="soccer")
    html = host_client.get(_url(started)).content.decode()
    for head in ("MAC", "Team (optional)", "Label / robot number", "Actions"):
        assert head in html
    assert ">Type<" not in html


def test_no_soccer_league_means_nothing_to_register(host_client, tournament):
    html = host_client.get(_url(tournament)).content.decode()
    assert "No soccer league: nothing to register." in html
    assert "Register a module" not in html


def test_register_a_module_with_an_optional_team_and_return_to_the_step(host_client, started):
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


def test_a_duplicate_mac_is_refused(host_client, started):
    LeagueFactory(tournament=started, league_type="soccer")
    host_client.post(_url(started), {"mac_address": "AA:BB:CC:DD:EE:01"})
    response = host_client.post(_url(started), {"mac_address": "aa:bb:cc:dd:ee:01"})
    assert response.status_code == 400 and Module.objects.count() == 1


def test_access(client_for, tournament):
    LeagueFactory(tournament=tournament, league_type="soccer")
    assert client_for("anon").get(_url(tournament)).status_code in (302, 404)
    assert client_for("viewer").get(_url(tournament)).status_code == 404
    assert client_for("host").get(_url(tournament)).status_code == 200
    assert (
        client_for("referee")
        .post(_url(tournament), {"mac_address": "AA:BB:CC:DD:EE:03"})
        .status_code
        == 403
    )
