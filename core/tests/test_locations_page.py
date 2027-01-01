"""The Fields & rooms page (``core.views.locations``): the locations on a venue-only calendar and
one panel to add, rename, retype, re-league and delete them."""

import datetime

import pytest
from django.test import Client
from django.urls import reverse

from core.models import Field, TeamEvent
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
)
from soccer.tests.factories import FieldAvailabilityFactory
from soccer.tests.scheduling_helpers import at, scheduled_match
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


def _page(tournament, **query):
    url = reverse("tournament:locations", kwargs={"slug": tournament.slug})
    return url + ("?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else "")


def _add_page(tournament):
    return reverse("tournament:locations_add", kwargs={"slug": tournament.slug})


@pytest.fixture
def rescue_league(tournament):
    return LeagueFactory(
        tournament=tournament, abbrev="RL", name="Rescue Line", league_type="rescue"
    )


@pytest.fixture
def rescue_committee(tournament):
    client = Client()
    client.force_login(make_caller("rescue.committee", tournament))
    return client


def _add_named(client, tournament, league, names):
    data = {"group": "soccer", "table_type": "1v1", "leagues": [league.pk], "names": names}
    # A name start and count as the form sends them beside the list.
    return client.post(_add_page(tournament), {**data, "prefix": "Field", "count": "5"})


def test_adding_fields_by_their_full_names(host_client, tournament, league):
    response = _add_named(
        host_client,
        tournament,
        league,
        "Jr-SSL-Field 1\r\n\r\n  Jr-SSL-Field   2 \r\nMain Hall 3\r\n",
    )
    assert response.status_code == 302
    made = Field.objects.filter(tournament=tournament).order_by("name")
    assert [(f.name, f.short_name, f.table_type, list(f.leagues.all())) for f in made] == [
        (name, name, "1v1", [league])
        for name in ("Jr-SSL-Field 1", "Jr-SSL-Field 2", "Main Hall 3")
    ]


def test_a_long_full_name_keeps_its_number_in_the_short_name(host_client, tournament, league):
    # The short name holds 20 characters and a soccer field's must hold a number.
    FieldFactory(tournament=tournament, name="Old", short_name="Soccer Lightweight 1")
    names = [
        "Soccer Lightweight Field 1",  # its short name is taken: counted on before the number
        "Soccer Lightweight Field 2",
        "Hall B Entry League Field 12",
        "Hall 3 of the Entrance League",  # the number is within the cut
    ]
    assert _add_named(host_client, tournament, league, "\n".join(names)).status_code == 302
    short = dict(tournament.fields.values_list("name", "short_name"))
    assert [short[name] for name in names] == [
        "Soccer Lightwe (2) 1",
        "Soccer Lightweight 2",
        "Hall B Entry Leag 12",
        "Hall 3 of the Entran",
    ]


@pytest.mark.parametrize(
    ("names", "error"),
    [
        ("Pitch 1\npitch 1", "“pitch 1” is in the list twice."),
        ("Pitch 1\narena 1", "“Arena 1” is already in use; pick another name."),
        ("Pitch 1\nMain Hall", "“Main Hall”: Field name must contain a number."),
        (
            "Pitch 1\nThe hall next to the entrance",
            "“The hall next to the entrance”: Field name must contain a number.",
        ),
        ("\n".join(f"Pitch {n}" for n in range(1, 62)), "Over the limit: “Pitch 61”."),
        (
            "arena 1\nPitch 1\nARENA 2",
            "These names are already used here: “Arena 1”, “Arena 2”.",
        ),
    ],
    ids=["twice", "in use", "no number", "long, no number", "too many", "two in use"],
)
def test_a_bad_name_in_the_list_adds_nothing(host_client, tournament, league, names, error):
    FieldFactory(tournament=tournament, name="Arena 1", short_name="A1")
    FieldFactory(tournament=tournament, name="Arena 2", short_name="A2")
    response = _add_named(host_client, tournament, league, names)
    assert response.status_code == 400
    assert error in response.context["error"]
    assert "short name" not in response.context["error"]  # nobody typed one
    assert response.context["values"]["names"] == names
    assert list(tournament.fields.values_list("name", flat=True)) == ["Arena 1", "Arena 2"]


def test_the_locations_page_shows_its_data_and_is_linked_from_the_sports(
    host_client, client_for, tournament, league, rescue_league
):
    field = FieldFactory(tournament=tournament, name="Field 1", table_type="1v1")
    FieldAvailabilityFactory(field=field, date=tournament.start_date)
    scheduled_match(StageFactory(league=league), field=field, start=at(tournament, 9))
    FieldFactory(tournament=tournament, name="Field 2")
    FieldFactory(tournament=tournament, name="Room 1", group="room")
    team = TeamFactory(league=league, name="Robo One")
    start = at(tournament, 12)
    for name, kind in (("Lunch", "lunch"), ("Opening", "ceremony"), ("Team photo", "other")):
        event = TeamEvent.objects.create(
            tournament=tournament,
            name=name,
            kind=kind,
            starts_at=start,
            ends_at=start + datetime.timedelta(hours=1),
        )
        if name == "Team photo":
            event.teams.set([team])

    # The calendar shows the locations and the venue-wide items only.
    page = host_client.get(_page(tournament))
    data = page.context["data"]
    assert data["matches"] == [] and data["unplaced"] == [] and data["teams"] == []
    assert sorted(e["name"] for e in data["events"]) == ["Lunch", "Opening"]
    types = {t["name"]: t["typeLine"] for t in data["tables"]}
    assert types["Field 1"] == "1v1" and types["Room 1"] == "room"
    # A refresh asks for the same cut; it drops people and ignores show-by copies.
    refreshed = host_client.get(data["urls"]["data"]).json()
    assert refreshed["venue"] and refreshed["matches"] == []
    assert sorted(e["name"] for e in refreshed["events"]) == ["Lunch", "Opening"]
    by_team = host_client.get(data["urls"]["data"] + "&by=team").json()
    assert "base" not in by_team and by_team["by"] == "location"
    assert [t["name"] for t in by_team["tables"]] == [t["name"] for t in data["tables"]]
    assert all(e["people"] == [] for e in by_team["events"])

    # The panel says where the hours come from.
    notes = {loc["name"]: loc["hours"] for loc in page.context["panel_data"]["locations"]}
    assert notes["Field 1"] == "Painted on the calendar for 1 day."
    assert notes["Field 2"].startswith("From its leagues: ")
    assert notes["Room 1"].startswith("From the tournament: ")

    # A sport's entry lists only its leagues and the shared spaces in "show".
    def shown(**query):
        groups = host_client.get(_page(tournament, **query)).context["show_groups"]
        return {str(g): [v for v, _label in items] for g, items in groups}

    assert shown() == {
        "Soccer fields": [f"soccer:{league.pk}"],
        "Rescue fields": [f"rescue:{rescue_league.pk}"],
        "Shared locations": ["rooms", "other"],
    }
    assert shown(sport="rescue") == {
        "Rescue fields": [f"rescue:{rescue_league.pk}"],
        "Shared locations": ["rooms", "other"],
    }
    picked = f"rescue:{rescue_league.pk}"
    page = host_client.get(_page(tournament, sport="rescue", show=f"{picked},soccer:{league.pk},x"))
    assert page.context["show_picked"] == [picked]  # another sport's league and junk are dropped

    # The sidebar and the sport groups link the page, and the league page for who may open it.
    html = host_client.get(_page(tournament)).content.decode()
    assert f'href="{_page(tournament)}"' in html
    assert ">Fields &amp; rooms<" in html
    assert f'href="{_page(tournament)}?sport=rescue"' in html
    assert f'href="{_page(tournament)}?sport=soccer"' in html
    assert "/rescue/fields/" not in html
    detail = reverse("tournament:league_detail", kwargs={"slug": tournament.slug, "abbrev": "IR"})
    for role, linked in (("host", True), ("viewer", False)):
        html = client_for(role).get(detail).content.decode()
        assert (f'href="{_page(tournament)}?sport=soccer"' in html) is linked, role

    # The old fields pages open the new page.
    base = f"/t/{tournament.slug}"
    for old, query in [
        ("/fields/new/", ""),
        ("/fields/{pk}/", "?location={pk}"),
        ("/fields/{pk}/edit/", "?location={pk}"),
        ("/leagues/IR/fields/", "?sport=soccer"),
        ("/leagues/IR/fields/{pk}/", "?sport=soccer&location={pk}"),
        ("/rescue/fields/", "?sport=rescue"),
    ]:
        response = host_client.get(base + old.format(pk=field.pk))
        assert response.status_code == 302, old
        assert response.url == _page(tournament) + query.format(pk=field.pk), old
