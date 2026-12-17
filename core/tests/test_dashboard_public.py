"""The tournament page for visitors and people below the committee, and their sidebar."""

import datetime

import pytest
from django.urls import reverse

from core.models import HiddenReadyDisplay, ScreenConfig, TeamEvent, tournament_tz
from core.publish.state import set_published
from core.tests.factories import FieldFactory, LeagueFactory, TeamFactory
from core.tests.sidebar_helpers import sidebar_html
from tests.helpers import get_home, pick_rows

pytestmark = pytest.mark.django_db


def _url(tournament):
    return reverse("tournament:dashboard", kwargs={"slug": tournament.slug})


def test_visitor_sees_the_hero_and_no_staff_panels(client, public_tournament):
    public_tournament.description = "Two days of robots.\nBring a lunch."
    public_tournament.save()
    html = client.get(_url(public_tournament)).content.decode()
    assert "Two days of robots.<br>Bring a lunch." in html
    assert "Properties" not in html
    assert "data-visibility-strip" not in html
    assert reverse("tournament:edit", kwargs={"slug": public_tournament.slug}) not in html
    assert 'class="main-head-actions"' not in html


def test_picking_a_team_in_the_finder_opens_its_schedule(client, public_tournament):
    team = TeamFactory(league=LeagueFactory(tournament=public_tournament, abbrev="SC"))
    response = client.get(_url(public_tournament))
    assert (str(team.pk), f"{team.name} · {team.league.name}", False) in pick_rows(
        response.content.decode(), "team"
    )
    response = client.get(_url(public_tournament), {"team": team.pk})
    assert response.url == reverse(
        "tournament:team_schedule",
        kwargs={"slug": public_tournament.slug, "abbrev": "SC", "team_pk": team.pk},
    )


def _entries(html):
    return {
        name: f"<span>{label}</span>" in html
        for name, label in (
            ("Dashboard", "Dashboard"),
            ("My schedule", "My schedule"),
            ("Teams", "Teams"),
            ("Fields", "Fields &amp; rooms"),
        )
    }


def test_referee_sidebar_has_only_their_entries(client_for, public_tournament):
    side = sidebar_html(client_for("referee"), _url(public_tournament))
    assert _entries(side) == {
        "Dashboard": True,
        "My schedule": True,
        "Teams": False,
        "Fields": False,
    }


def test_committee_sidebar_keeps_the_tournament_pages(client_for, public_tournament):
    side = sidebar_html(client_for("soccer.committee"), _url(public_tournament))
    assert _entries(side) | {"My schedule": False} == {
        "Dashboard": True,
        "My schedule": False,
        "Teams": True,
        "Fields": True,
    }


def test_home_has_no_sidebar_below_the_committee(client_for):
    assert '<aside class="sidebar"' not in get_home(client_for("referee")).content.decode()
    assert '<aside class="sidebar"' in get_home(client_for("host")).content.decode()


def test_the_displays_card_lists_the_public_displays_and_shows_one_in_the_same_tab(
    client, public_tournament
):
    t = public_tournament
    soccer = LeagueFactory(tournament=t, abbrev="SV", name="Soccer Vision", league_type="soccer")
    LeagueFactory(tournament=t, abbrev="RL", name="Rescue Line", league_type="rescue")
    hall = ScreenConfig.objects.create(tournament=t, name="Soccer hall")
    hall.leagues.set([soccer])
    ScreenConfig.objects.create(tournament=t, name="Staff only", public=False).leagues.set([soccer])
    HiddenReadyDisplay.objects.create(tournament=t, key="next")
    room = FieldFactory(tournament=t, group="room", name="Room 1")
    # A room with no public interview stays off the list: its door hides the room's name too.
    FieldFactory(tournament=t, group="room", name="Staff room")
    start = datetime.datetime.combine(t.start_date, datetime.time(10), tzinfo=tournament_tz(t))
    talk = TeamEvent.objects.create(
        tournament=t,
        name="Interview",
        kind="interview",
        public=True,
        starts_at=start,
        ends_at=start + datetime.timedelta(minutes=15),
    )
    talk.fields.add(room)
    set_published([talk], "publish")
    html = client.get(_url(t)).content.decode()
    assert [(row[0], row[1]) for row in pick_rows(html, "display")] == [
        (f"display-{hall.pk}", "Soccer hall · SV"),
        (f"next-{soccer.pk}", "Soccer Vision"),
        (f"room-{room.pk}", "Room 1"),
    ]
    assert ">Next matches<" in html and ">Room doors<" in html
    card = html[html.index('id="displays-title"') :]
    form = card[card.rindex("<form", 0, card.index("Show</button>")) : card.index("Show</button>")]
    assert f'action="{reverse("tournament:show_display", args=[t.slug])}"' in form
    assert "target=" not in form


def test_the_displays_card_is_left_out_when_nothing_is_public(client, public_tournament):
    t = public_tournament
    LeagueFactory(tournament=t, abbrev="RL", league_type="rescue")
    assert 'id="displays-title"' not in client.get(_url(t)).content.decode()
    ScreenConfig.objects.create(tournament=t, name="Hall", public=False)
    assert 'id="displays-title"' not in client.get(_url(t)).content.decode()


def test_a_private_tournament_page_has_no_displays(client_for, tournament):
    LeagueFactory(tournament=tournament, abbrev="SV")
    html = client_for("referee").get(_url(tournament)).content.decode()
    assert 'id="displays-title"' not in html
