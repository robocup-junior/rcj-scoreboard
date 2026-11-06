"""The one-line note on every page that sets hours (P-S14, SLICE-3 c)."""

import pytest
from django.urls import reverse

from core import wizard
from core.tests.factories import LeagueFactory

pytestmark = pytest.mark.django_db

NOTE = "These hours guide automatic scheduling and give warnings when broken; they never stop you."


def _get(client, name, tournament, **kwargs):
    url = reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})
    return client.get(url).content.decode()


@pytest.mark.parametrize(
    ("name", "kwargs"),
    [
        ("edit", {}),
        ("field_list_all", {}),
        ("referee_list", {}),
        ("calendar", {}),
        ("league_create", {}),
    ],
)
def test_the_note_is_on_each_page_that_sets_hours_once(host_client, tournament, name, kwargs):
    wizard.enable(tournament)
    wizard.go(tournament, wizard.Position("breaks"))
    html = _get(host_client, name, tournament, **kwargs)
    assert html.count(NOTE) == 1, name


def test_the_note_is_on_the_league_edit_page_and_the_create_page(
    host_client, tournament, client_for
):
    league = LeagueFactory(tournament=tournament, abbrev="SV")
    assert _get(host_client, "league_edit", tournament, abbrev=league.abbrev).count(NOTE) == 1
    assert client_for("region_admin").get("/tournaments/new/").content.decode().count(NOTE) == 1
