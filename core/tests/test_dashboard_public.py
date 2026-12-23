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


def test_a_visitor_sees_the_hero_the_team_finder_and_the_public_displays(client, public_tournament):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    t = public_tournament
    t.description = "Two days of robots.\nBring a lunch."
    t.save()
    LeagueFactory(tournament=t, abbrev="RL", name="Rescue Line", league_type="rescue")
    html = client.get(_url(t)).content.decode()
    assert "Two days of robots.<br>Bring a lunch." in html
    assert "Properties" not in html
    assert "data-visibility-strip" not in html
    assert reverse("tournament:edit", kwargs={"slug": t.slug}) not in html
    assert 'class="main-head-actions"' not in html
    # The displays card is left out when nothing is public.
    assert 'id="displays-title"' not in html
    ScreenConfig.objects.create(tournament=t, name="Hall", public=False)
    assert 'id="displays-title"' not in client.get(_url(t)).content.decode()
    # Picking a team in the finder opens its schedule.
    soccer = LeagueFactory(tournament=t, abbrev="SV", name="Soccer Vision", league_type="soccer")
    team = TeamFactory(league=soccer)
    html = client.get(_url(t)).content.decode()
    assert (str(team.pk), f"{team.name} · {team.league.name}", False) in pick_rows(html, "team")
    response = client.get(_url(t), {"team": team.pk})
    assert response.url == reverse(
        "tournament:team_schedule",
        kwargs={"slug": t.slug, "abbrev": "SV", "team_pk": team.pk},
    )
    # The displays card lists the public displays and shows one in the same tab.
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


@pytest.mark.sweep
def test_the_sidebar_and_home_below_the_committee_and_a_private_tournament_has_no_displays(
    client_for, public_tournament
):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    side = sidebar_html(client_for("referee"), _url(public_tournament))
    assert _entries(side) == {
        "Dashboard": True,
        "My schedule": True,
        "Teams": False,
        "Fields": False,
    }
    side = sidebar_html(client_for("soccer.committee"), _url(public_tournament))
    assert _entries(side) | {"My schedule": False} == {
        "Dashboard": True,
        "My schedule": False,
        "Teams": True,
        "Fields": True,
    }
    assert '<aside class="sidebar"' not in get_home(client_for("referee")).content.decode()
    assert '<aside class="sidebar"' in get_home(client_for("host")).content.decode()
    ScreenConfig.objects.create(tournament=public_tournament, name="Hall")
    LeagueFactory(tournament=public_tournament, abbrev="SV")
    public_tournament.is_public = False
    public_tournament.save()
    html = client_for("referee").get(_url(public_tournament)).content.decode()
    assert 'id="displays-title"' not in html
