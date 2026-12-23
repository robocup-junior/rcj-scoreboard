"""The Fields & rooms page (``core.views.locations``): the locations on a venue-only calendar and
one panel to add, rename, retype, re-league and delete them."""

import datetime

import pytest
from django.contrib.messages import get_messages
from django.test import Client
from django.urls import reverse

from core.models import Field, TeamEvent
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
)
from rescue.tests.factories import RescueFieldFactory, RescueRunFactory
from soccer.models import FieldAvailability
from soccer.tests.factories import FieldAvailabilityFactory
from soccer.tests.scheduling_helpers import at, scheduled_match
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


def _page(tournament, **query):
    url = reverse("tournament:locations", kwargs={"slug": tournament.slug})
    return url + ("?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else "")


def _add_page(tournament, **query):
    url = reverse("tournament:locations_add", kwargs={"slug": tournament.slug})
    return url + ("?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else "")


def _messages(response):
    return [str(m) for m in get_messages(response.wsgi_request)]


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


def _save(client, field, *leagues, **values):
    data = {
        "action": "save",
        "pk": field.pk,
        "name": field.name,
        "table_type": field.table_type,
        "leagues": [lg.pk for lg in leagues],
        **values,
    }
    return client.post(_page(field.tournament), data)


@pytest.mark.sweep
def test_adding_locations(
    rescue_committee, host_client, client_for, tournament, league, rescue_league
):
    # The rescue entry adds three numbered line fields, and a second batch numbers on.
    page = rescue_committee.get(_page(tournament, sport="rescue"))
    assert page.status_code == 200
    assert page.context["show"] == "rescue"
    assert [g["group"] for g in page.context["add_groups"]] == ["rescue"]
    line = {
        "action": "add",
        "group": "rescue",
        "table_type": "line",
        "prefix": "Line",
        "leagues": [rescue_league.pk],
    }
    response = rescue_committee.post(
        _add_page(tournament, sport="rescue"), {**line, "count": "3", "sport": "rescue"}
    )
    assert response.status_code == 302
    assert response.url == _page(tournament, sport="rescue")
    made = list(
        Field.objects.filter(tournament=tournament, name__startswith="Line").order_by("name")
    )
    assert [(f.name, f.short_name, f.group, f.table_type) for f in made] == [
        ("Line 1", "L1", "rescue", "line"),
        ("Line 2", "L2", "rescue", "line"),
        ("Line 3", "L3", "rescue", "line"),
    ]
    assert all(list(f.leagues.all()) == [rescue_league] for f in made)
    assert _messages(response) == ["Added 3 fields (Line 1, Line 2, Line 3)."]
    rescue_committee.post(_add_page(tournament), {**line, "count": "1"})
    assert Field.objects.filter(name="Line 4").exists()
    # A committee controlling every rescue league adds fields without picking leagues.
    data = {"action": "add", "group": "rescue", "table_type": "line", "prefix": "Beam"}
    assert rescue_committee.post(_add_page(tournament), {**data, "count": "2"}).status_code == 302
    beams = Field.objects.filter(tournament=tournament, name__startswith="Beam")
    assert beams.count() == 2 and not any(f.leagues.exists() for f in beams)
    # It adds only its own sport's fields and no rooms.
    for group, table_type in (("soccer", "1v1"), ("room", "")):
        response = rescue_committee.post(
            _add_page(tournament),
            {
                "action": "add",
                "group": group,
                "table_type": table_type,
                "prefix": "Field",
                "count": "2",
                "leagues": [league.pk],
            },
        )
        assert response.status_code == 400, group
        assert response.context["error"].startswith("Choose what to add"), group
    assert not Field.objects.filter(tournament=tournament, group__in=["soccer", "room"]).exists()

    # The host adds rooms without a type or leagues.
    response = host_client.post(
        _add_page(tournament),
        {
            "action": "add",
            "group": "room",
            "table_type": "1v1",
            "prefix": "Interview room",
            "count": "2",
        },
    )
    assert response.status_code == 302
    rooms = list(Field.objects.filter(group="room").order_by("name"))
    assert [(r.name, r.table_type) for r in rooms] == [
        ("Interview room 1", ""),
        ("Interview room 2", ""),
    ]
    # A refused add shows the page again with what was typed.
    response = host_client.post(
        _add_page(tournament),
        {
            "action": "add",
            "group": "soccer",
            "table_type": "1v1",
            "prefix": "Field",
            "count": "0",
            "leagues": [league.pk],
        },
    )
    assert response.status_code == 400
    assert response.context["values"]["prefix"] == "Field"
    assert response.context["error"] == "How many: enter a number from 1 to 60."
    assert not Field.objects.filter(group="soccer").exists()
    # Another tournament's league is refused.
    their_league = LeagueFactory(tournament=TournamentFactory(), abbrev="XL")
    added = host_client.post(
        _add_page(tournament),
        {
            "action": "add",
            "group": "soccer",
            "table_type": "1v1",
            "prefix": "Pitch",
            "count": "1",
            "leagues": [their_league.pk],
        },
    )
    assert added.status_code == 400
    assert not Field.objects.filter(tournament=tournament, name__startswith="Pitch").exists()

    # Numbering goes on past a name in another case.
    FieldFactory(tournament=tournament, name="field 1", short_name="f1")
    response = host_client.post(
        _add_page(tournament),
        {"group": "soccer", "table_type": "1v1", "prefix": "Field", "count": "1"},
    )
    assert response.status_code == 302
    assert set(tournament.fields.filter(group="soccer").values_list("name", flat=True)) == {
        "field 1",
        "Field 2",
    }

    # The edit card's more options apply to every new field: a feature field is a soccer field,
    # a room is never a test field.
    data = {"table_type": "1v1", "prefix": "Pitch", "count": "2", "is_test": "on"}
    response = host_client.post(
        _add_page(tournament), {**data, "group": "soccer", "feature_table": "on"}
    )
    assert response.status_code == 302
    made = Field.objects.filter(tournament=tournament, name__startswith="Pitch")
    assert [(f.is_test, f.feature_table) for f in made] == [(True, True), (True, True)]
    lane = {
        **data,
        "group": "rescue",
        "table_type": "line",
        "prefix": "Lane",
        "feature_table": "on",
    }
    host_client.post(_add_page(tournament), lane)
    lane = Field.objects.get(tournament=tournament, name="Lane 1")
    assert (lane.is_test, lane.feature_table) == (True, False)
    host_client.post(
        _add_page(tournament), {**data, "group": "room", "prefix": "Hall", "count": "1"}
    )
    assert not Field.objects.get(tournament=tournament, name="Hall 1").is_test

    # The add page starts on the sport's group, and cancel goes back.
    page = host_client.get(_add_page(tournament, sport="rescue", show="rooms", day="2030-01-02"))
    assert page.status_code == 200
    assert page.context["values"]["group"] == "rescue"
    assert page.context["cancel_url"] == _page(
        tournament, sport="rescue", show="rooms", day="2030-01-02"
    )
    # Who may add nothing is sent back.
    scorer = client_for("scorer")
    response = scorer.get(_add_page(tournament, sport="rescue"))
    assert response.status_code == 302 and response.url == _page(tournament, sport="rescue")
    scorer.post(_add_page(tournament), {"group": "room", "prefix": "Atrium", "count": "1"})
    assert not Field.objects.filter(tournament=tournament, name__startswith="Atrium").exists()


@pytest.mark.sweep
def test_saving_a_location(host_client, rescue_committee, tournament, league, rescue_league):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    field = FieldFactory(tournament=tournament, name="Field 1", short_name="F1", table_type="1v1")
    field.leagues.set([league])
    response = _save(host_client, field, league, vis, name="Pitch 1", table_type="2v2")
    assert response.status_code == 302
    assert _messages(response) == ["Saved Pitch 1."]
    field.refresh_from_db()
    assert (field.name, field.short_name, field.table_type) == ("Pitch 1", "P1", "2v2")
    assert set(field.leagues.all()) == {league, vis}
    assert _save(host_client, field).status_code == 302  # no league picked: every league
    assert not field.leagues.exists()

    # A refused save shows the panel again with the reason.
    FieldFactory(tournament=tournament, name="Field 2", short_name="F2")
    other = FieldFactory(tournament=tournament, name="Field 3", short_name="F3")
    response = _save(host_client, other, name="Main")
    assert response.status_code == 400
    panel = response.context["panel_data"]["panel"]
    assert (panel["mode"], panel["id"], panel["values"]["name"]) == ("edit", other.pk, "Main")
    assert "Field name must contain a number." in panel["error"]
    other.refresh_from_db()
    assert other.name == "Field 3"

    # The edit card keeps the test and feature flags to the groups that have them.
    room = FieldFactory(tournament=tournament, name="Room 1", group="room")
    line = RescueFieldFactory(tournament=tournament, name="Line 1")
    assert _save(host_client, room, is_test="on", feature_table="on").status_code == 302
    assert (
        _save(host_client, line, rescue_league, is_test="on", feature_table="on").status_code == 302
    )
    room.refresh_from_db()
    line.refresh_from_db()
    assert (room.is_test, room.feature_table) == (False, False)
    assert (line.is_test, line.feature_table) == (True, False)

    # Renaming a room keeps a custom short name but follows an automatic one.
    auto = FieldFactory(
        tournament=tournament, group="room", name="Interview Room 3 1", short_name="I31"
    )
    custom = FieldFactory(tournament=tournament, group="room", name="Hall 2", short_name="Main")
    _save(host_client, auto, name="Interview Room 3", short_name="I31")
    _save(host_client, custom, name="Hall 9", short_name="Main")
    auto.refresh_from_db()
    custom.refresh_from_db()
    assert auto.short_name == "I3"
    assert custom.short_name == "Main"

    # An unknown action is refused.
    assert (
        host_client.post(_page(tournament), {"action": "rename", "pk": room.pk}).status_code == 400
    )

    # A rescue committee reads the other locations but cannot change them.
    locations = {
        loc["name"]: loc["writable"]
        for loc in rescue_committee.get(_page(tournament)).context["panel_data"]["locations"]
    }
    assert locations["Line 1"] is True and locations["Room 1"] is False
    response = _save(rescue_committee, room, name="Room 2")
    assert _messages(response) == ["You may not change Room 1."]
    room.refresh_from_db()
    assert room.name == "Room 1"
    assert _save(rescue_committee, line, rescue_league, name="Line B").status_code == 302
    line.refresh_from_db()
    assert line.name == "Line B"

    # Another tournament's field and league are refused.
    theirs = FieldFactory(tournament=TournamentFactory(), name="Their field")
    window = FieldAvailabilityFactory(field=theirs)
    their_league = LeagueFactory(tournament=theirs.tournament, abbrev="XL")
    saved = host_client.post(
        _page(tournament),
        {"action": "save", "pk": theirs.pk, "name": "Mine now", "table_type": theirs.table_type},
    )
    deleted = host_client.post(_page(tournament), {"action": "delete", "pk": theirs.pk})
    assert (saved.status_code, deleted.status_code) == (404, 404)
    theirs.refresh_from_db()
    assert theirs.name == "Their field"
    assert FieldAvailability.objects.filter(pk=window.pk).exists()
    mine = FieldFactory(tournament=tournament, name="Field 7")
    assert _save(host_client, mine, their_league).status_code == 400
    assert not mine.leagues.filter(pk=their_league.pk).exists()


@pytest.mark.sweep
def test_deleting_a_location(host_client, tournament, league, rescue_league):
    from core.publish.state import set_published

    # An unused field takes its hours along.
    unused = FieldFactory(tournament=tournament, name="Field 9")
    window = FieldAvailabilityFactory(field=unused)
    response = host_client.post(
        _page(tournament, sport="soccer"), {"action": "delete", "pk": unused.pk, "sport": "soccer"}
    )
    assert response.status_code == 302
    assert response.url == _page(tournament, sport="soccer")
    assert _messages(response) == ["Deleted Field 9."]
    assert not Field.objects.filter(pk=unused.pk).exists()
    assert not FieldAvailability.objects.filter(pk=window.pk).exists()

    # A used one is refused and names what uses it.
    field = FieldFactory(tournament=tournament, name="Field 1")
    match = scheduled_match(StageFactory(league=league), field=field, start=at(tournament, 9))
    line = RescueFieldFactory(tournament=tournament, name="Line A")
    stage = StageFactory(league=rescue_league, league_app="rescue", stage_type="line")
    run = RescueRunFactory(stage=stage, field=line, team=TeamFactory(league=rescue_league))
    room = FieldFactory(tournament=tournament, name="Room 1", group="room")
    start = at(tournament, 12)
    lunch = TeamEvent.objects.create(
        tournament=tournament,
        name="Lunch",
        kind="lunch",
        starts_at=start,
        ends_at=start + datetime.timedelta(hours=1),
    )
    lunch.fields.set([room])
    for location, used in (
        (field, f"1 match ({match.code})"),
        (line, f"1 run ({run.team.name})"),
        (room, "1 calendar item (Lunch)"),
    ):
        response = host_client.post(_page(tournament), {"action": "delete", "pk": location.pk})
        assert response.status_code == 302
        assert response.url == _page(tournament) + f"?location={location.pk}"
        assert _messages(response)[-1:] == [
            f"{location.name} is not deleted: it is used by {used}. "
            "Move them to another location first."
        ]
        assert Field.objects.filter(pk=location.pk).exists()

    # Teams see a calendar item as it was published: its published room stays until the move
    # to another room is published too.
    old, new = (FieldFactory(tournament=tournament, name=n, group="room") for n in ("A", "B"))
    item = TeamEvent.objects.create(
        tournament=tournament,
        name="Interview",
        kind="interview",
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=20),
    )
    item.fields.set([old])
    set_published([item], "publish")
    item.save()
    item.fields.set([new])  # a move nobody has published yet
    response = host_client.post(_page(tournament), {"action": "delete", "pk": old.pk})
    assert _messages(response)[-1].startswith("A is not deleted: it is used by 1 calendar item")
    assert Field.objects.filter(pk=old.pk).exists()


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
