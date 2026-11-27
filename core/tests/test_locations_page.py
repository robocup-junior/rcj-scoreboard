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
from tests.helpers import assert_access, make_caller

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


def test_the_rescue_entry_adds_three_numbered_line_fields(
    rescue_committee, tournament, rescue_league
):
    page = rescue_committee.get(_page(tournament, sport="rescue"))
    assert page.status_code == 200
    assert page.context["show"] == "rescue"
    assert [g["group"] for g in page.context["add_groups"]] == ["rescue"]

    response = rescue_committee.post(
        _add_page(tournament, sport="rescue"),
        {
            "action": "add",
            "group": "rescue",
            "table_type": "line",
            "prefix": "Line",
            "count": "3",
            "leagues": [rescue_league.pk],
            "sport": "rescue",
        },
    )

    assert response.status_code == 302
    assert response.url == _page(tournament, sport="rescue")
    made = list(Field.objects.filter(tournament=tournament).order_by("name"))
    assert [(f.name, f.short_name, f.group, f.table_type) for f in made] == [
        ("Line 1", "L1", "rescue", "line"),
        ("Line 2", "L2", "rescue", "line"),
        ("Line 3", "L3", "rescue", "line"),
    ]
    assert all(list(f.leagues.all()) == [rescue_league] for f in made)
    assert _messages(response) == ["Added 3 fields (Line 1, Line 2, Line 3)."]
    # A second batch numbers on.
    rescue_committee.post(
        _add_page(tournament),
        {
            "action": "add",
            "group": "rescue",
            "table_type": "line",
            "prefix": "Line",
            "count": "1",
            "leagues": [rescue_league.pk],
        },
    )
    assert Field.objects.filter(name="Line 4").exists()


def test_a_committee_adds_only_its_own_sports_fields_and_no_rooms(
    rescue_committee, tournament, league, rescue_league
):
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
        assert response.status_code == 400
        assert response.context["error"].startswith("Choose what to add")
    assert not Field.objects.filter(tournament=tournament).exists()


def test_the_host_adds_rooms_without_a_type_or_leagues(host_client, tournament):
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


def test_a_refused_add_shows_the_page_again_with_what_was_typed(host_client, tournament, league):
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
    assert not Field.objects.exists()


def test_renaming_retyping_and_re_leaguing_a_field(host_client, tournament, league):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    field = FieldFactory(tournament=tournament, name="Field 1", short_name="F1", table_type="1v1")
    field.leagues.set([league])

    response = _save(host_client, field, league, vis, name="Pitch 1", table_type="2v2")

    assert response.status_code == 302
    assert _messages(response) == ["Saved Pitch 1."]
    field.refresh_from_db()
    assert (field.name, field.short_name, field.table_type) == ("Pitch 1", "P1", "2v2")
    assert set(field.leagues.all()) == {league, vis}
    # No league picked: every league of the group.
    assert _save(host_client, field).status_code == 302
    assert not field.leagues.exists()


def test_a_refused_save_shows_the_panel_again_with_the_reason(host_client, tournament, league):
    FieldFactory(tournament=tournament, name="Field 2", short_name="F2")
    field = FieldFactory(tournament=tournament, name="Field 1", short_name="F1")

    response = _save(host_client, field, name="Main")

    assert response.status_code == 400
    panel = response.context["panel_data"]["panel"]
    assert (panel["mode"], panel["id"], panel["values"]["name"]) == ("edit", field.pk, "Main")
    assert "Field name must contain a number." in panel["error"]
    field.refresh_from_db()
    assert field.name == "Field 1"


def test_deleting_an_unused_field_takes_its_hours_along(host_client, tournament, league):
    field = FieldFactory(tournament=tournament, name="Field 9")
    window = FieldAvailabilityFactory(field=field)

    response = host_client.post(
        _page(tournament, sport="soccer"), {"action": "delete", "pk": field.pk, "sport": "soccer"}
    )

    assert response.status_code == 302
    assert response.url == _page(tournament, sport="soccer")
    assert _messages(response) == ["Deleted Field 9."]
    assert not Field.objects.filter(pk=field.pk).exists()
    assert not FieldAvailability.objects.filter(pk=window.pk).exists()


def test_deleting_a_used_location_is_refused_and_names_what_uses_it(
    host_client, tournament, league, rescue_league
):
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


def test_the_calendar_shows_locations_and_venue_wide_items_only(host_client, tournament, league):
    field = FieldFactory(tournament=tournament, name="Field 1", table_type="1v1")
    scheduled_match(StageFactory(league=league), field=field, start=at(tournament, 9))
    room = FieldFactory(tournament=tournament, name="Room 1", group="room")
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

    page = host_client.get(_page(tournament))
    data = page.context["data"]
    assert data["matches"] == [] and data["unplaced"] == [] and data["teams"] == []
    assert sorted(e["name"] for e in data["events"]) == ["Lunch", "Opening"]
    assert {t["name"]: t["typeLine"] for t in data["tables"]} == {
        "Field 1": "1v1",
        "Room 1": "room",
    }
    assert room.pk in {t["id"] for t in data["tables"]}
    # A refresh asks for the same cut.
    refreshed = host_client.get(data["urls"]["data"]).json()
    assert refreshed["venue"] and refreshed["matches"] == []
    assert sorted(e["name"] for e in refreshed["events"]) == ["Lunch", "Opening"]


def test_the_panel_says_where_the_hours_come_from(host_client, tournament, league):
    painted = FieldFactory(tournament=tournament, name="Field 1")
    FieldAvailabilityFactory(field=painted, date=tournament.start_date)
    FieldFactory(tournament=tournament, name="Field 2")
    FieldFactory(tournament=tournament, name="Room 1", group="room")

    notes = {
        loc["name"]: loc["hours"]
        for loc in host_client.get(_page(tournament)).context["panel_data"]["locations"]
    }

    assert notes["Field 1"] == "Painted on the calendar for 1 day."
    assert notes["Field 2"].startswith("From its leagues: ")
    assert notes["Room 1"].startswith("From the tournament: ")


def test_a_committee_reads_other_locations_but_cannot_change_them(
    rescue_committee, tournament, rescue_league
):
    room = FieldFactory(tournament=tournament, name="Room 1", group="room")
    line = RescueFieldFactory(tournament=tournament, name="Line A")
    locations = {
        loc["name"]: loc["writable"]
        for loc in rescue_committee.get(_page(tournament)).context["panel_data"]["locations"]
    }
    assert locations == {"Line A": True, "Room 1": False}

    response = _save(rescue_committee, room, name="Room 2")
    assert _messages(response) == ["You may not change Room 1."]
    room.refresh_from_db()
    assert room.name == "Room 1"
    assert _save(rescue_committee, line, rescue_league, name="Line B").status_code == 302
    line.refresh_from_db()
    assert line.name == "Line B"


def test_page_access(client_for, tournament, league):
    assert_access(client_for, _page(tournament), anon="login", viewer=404, scorer=200, host=200)


@pytest.mark.parametrize(
    ("old", "query"),
    [
        ("/fields/new/", ""),
        ("/fields/{pk}/", "?location={pk}"),
        ("/fields/{pk}/edit/", "?location={pk}"),
        ("/leagues/IR/fields/", "?sport=soccer"),
        ("/leagues/IR/fields/{pk}/", "?sport=soccer&location={pk}"),
        ("/rescue/fields/", "?sport=rescue"),
    ],
)
def test_the_old_fields_pages_open_the_new_page(host_client, tournament, league, old, query):
    field = FieldFactory(tournament=tournament)
    base = f"/t/{tournament.slug}"
    response = host_client.get(base + old.format(pk=field.pk))
    assert response.status_code == 302
    assert response.url == _page(tournament) + query.format(pk=field.pk)


def test_the_sidebar_and_the_sport_groups_link_the_page(
    host_client, tournament, league, rescue_league
):
    html = host_client.get(_page(tournament)).content.decode()
    assert f'href="{_page(tournament)}"' in html
    assert ">Fields &amp; rooms<" in html
    assert f'href="{_page(tournament)}?sport=rescue"' in html
    assert f'href="{_page(tournament)}?sport=soccer"' in html
    assert "/rescue/fields/" not in html


def test_a_committee_controlling_every_rescue_league_adds_any_league_fields(
    rescue_committee, tournament, rescue_league
):
    data = {
        "action": "add",
        "group": "rescue",
        "table_type": "line",
        "prefix": "Line",
        "count": "2",
    }
    assert rescue_committee.post(_add_page(tournament), data).status_code == 302
    made = Field.objects.filter(tournament=tournament, group="rescue")
    assert made.count() == 2 and not any(f.leagues.exists() for f in made)


def test_add_numbers_on_past_a_name_in_another_case(host_client, tournament):
    FieldFactory(tournament=tournament, name="field 1", short_name="f1")
    response = host_client.post(
        _add_page(tournament),
        {"group": "soccer", "table_type": "1v1", "prefix": "Field", "count": "1"},
    )
    assert response.status_code == 302
    assert set(tournament.fields.values_list("name", flat=True)) == {"field 1", "Field 2"}


def test_an_unknown_action_is_refused(host_client, tournament):
    field = FieldFactory(tournament=tournament, name="Field 1")
    response = host_client.post(_page(tournament), {"action": "rename", "pk": field.pk})
    assert response.status_code == 400


def test_the_data_cut_drops_people_and_show_by_copies(host_client, tournament, league):
    FieldFactory(tournament=tournament, name="Field 1")
    url = host_client.get(_page(tournament)).context["data"]["urls"]["data"]
    refreshed = host_client.get(url + "&by=team").json()
    assert "base" not in refreshed and refreshed["by"] == "location"
    assert [t["name"] for t in refreshed["tables"]] == ["Field 1"]
    assert all(e["people"] == [] for e in refreshed["events"])


@pytest.mark.parametrize(("role", "shown"), [("host", True), ("viewer", False)])
def test_the_league_page_links_the_page_for_who_may_open_it(
    client_for, tournament, league, role, shown
):
    url = reverse("tournament:league_detail", kwargs={"slug": tournament.slug, "abbrev": "IR"})
    html = client_for(role).get(url).content.decode()
    assert (f'href="{_page(tournament)}?sport=soccer"' in html) is shown


def test_a_sports_entry_lists_only_its_leagues_and_the_shared_spaces_in_show(
    host_client, tournament, league, rescue_league
):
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


def test_the_add_page_starts_on_the_sports_group_and_cancel_goes_back(
    host_client, tournament, rescue_league
):
    page = host_client.get(_add_page(tournament, sport="rescue", show="rooms", day="2030-01-02"))
    assert page.status_code == 200
    assert page.context["values"]["group"] == "rescue"
    assert page.context["cancel_url"] == _page(
        tournament, sport="rescue", show="rooms", day="2030-01-02"
    )


def test_the_add_page_sends_who_may_add_nothing_back(tournament, rescue_league):
    client = Client()
    client.force_login(make_caller("scorer", tournament))
    response = client.get(_add_page(tournament, sport="rescue"))
    assert response.status_code == 302 and response.url == _page(tournament, sport="rescue")
    client.post(_add_page(tournament), {"group": "room", "prefix": "Hall", "count": "1"})
    assert not Field.objects.filter(tournament=tournament).exists()


def test_add_applies_the_edit_cards_more_options_to_every_new_field(
    host_client, tournament, league, rescue_league
):
    data = {"table_type": "1v1", "prefix": "Pitch", "count": "2", "is_test": "on"}
    response = host_client.post(
        _add_page(tournament), {**data, "group": "soccer", "feature_table": "on"}
    )
    assert response.status_code == 302
    made = Field.objects.filter(tournament=tournament, name__startswith="Pitch")
    assert [(f.is_test, f.feature_table) for f in made] == [(True, True), (True, True)]
    # As on the edit card: a feature field is a soccer field, a room is never a test field.
    rescue = {
        **data,
        "group": "rescue",
        "table_type": "line",
        "prefix": "Lane",
        "feature_table": "on",
    }
    host_client.post(_add_page(tournament), rescue)
    lane = Field.objects.get(tournament=tournament, name="Lane 1")
    assert (lane.is_test, lane.feature_table) == (True, False)
    host_client.post(
        _add_page(tournament), {**data, "group": "room", "prefix": "Hall", "count": "1"}
    )
    assert not Field.objects.get(tournament=tournament, name="Hall 1").is_test


def test_the_edit_card_keeps_test_and_feature_flags_to_the_groups_that_have_them(
    host_client, tournament, rescue_league
):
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


def test_another_tournaments_field_and_league_are_refused(host_client, tournament, league):
    elsewhere = TournamentFactory()
    theirs = FieldFactory(tournament=elsewhere, name="Their field")
    window = FieldAvailabilityFactory(field=theirs)
    their_league = LeagueFactory(tournament=elsewhere, abbrev="XL")

    saved = host_client.post(
        _page(tournament),
        {"action": "save", "pk": theirs.pk, "name": "Mine now", "table_type": theirs.table_type},
    )
    deleted = host_client.post(_page(tournament), {"action": "delete", "pk": theirs.pk})
    assert (saved.status_code, deleted.status_code) == (404, 404)
    theirs.refresh_from_db()
    assert theirs.name == "Their field"
    assert FieldAvailability.objects.filter(pk=window.pk).exists()

    mine = FieldFactory(tournament=tournament, name="Field 1")
    assert _save(host_client, mine, their_league).status_code == 400
    assert not mine.leagues.filter(pk=their_league.pk).exists()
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


def test_a_room_a_published_item_still_shows_is_not_deleted(host_client, tournament):
    """Teams see a calendar item as it was published: its published room stays until the move
    to another room is published too."""
    from core.publish_state import set_published

    old, new = (FieldFactory(tournament=tournament, name=n, group="room") for n in ("A", "B"))
    start = at(tournament, 12)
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


def test_renaming_a_room_keeps_a_custom_short_name_but_follows_an_automatic_one(
    host_client, tournament
):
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
