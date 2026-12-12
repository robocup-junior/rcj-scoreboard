"""The tournament page for visitors and people below the committee, and their sidebar."""

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, TeamFactory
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
            ("My matches", "My matches"),
            ("Leagues", "Leagues"),
            ("Teams", "Teams"),
            ("Fields", "Fields &amp; rooms"),
        )
    }


def test_referee_sidebar_has_only_their_entries(client_for, public_tournament):
    side = sidebar_html(client_for("referee"), _url(public_tournament))
    assert _entries(side) == {
        "Dashboard": True,
        "My matches": True,
        "Leagues": False,
        "Teams": False,
        "Fields": False,
    }


def test_committee_sidebar_keeps_the_tournament_pages(client_for, public_tournament):
    side = sidebar_html(client_for("soccer.committee"), _url(public_tournament))
    assert _entries(side) | {"My matches": False} == {
        "Dashboard": True,
        "My matches": False,
        "Leagues": True,
        "Teams": True,
        "Fields": True,
    }


def test_home_has_no_sidebar_below_the_committee(client_for):
    assert '<aside class="sidebar"' not in get_home(client_for("referee")).content.decode()
    assert '<aside class="sidebar"' in get_home(client_for("host")).content.decode()


def test_a_public_tournament_page_has_a_displays_chooser(client, public_tournament):
    LeagueFactory(tournament=public_tournament, abbrev="SV", name="Soccer Vision")
    html = client.get(_url(public_tournament)).content.decode()
    start = html.index('id="displays-title"')
    card = html[start : html.index("</form>", start)]
    screen = reverse("tournament:venue_screen", kwargs={"slug": public_tournament.slug})
    assert f'action="{screen}" method="get" target="_blank"' in card
    assert "Soccer Vision (SV)" in card


def test_the_public_displays_card_lists_the_next_matches_screens(client, public_tournament):
    t = public_tournament
    soccer = LeagueFactory(tournament=t, abbrev="SV", name="Soccer Vision", league_type="soccer")
    rescue = LeagueFactory(tournament=t, abbrev="RL", name="Rescue Line", league_type="rescue")
    html = client.get(_url(t)).content.decode()
    start = html.index('id="displays-title"')
    card = html[start : html.index("</details>", html.index("Next matches", start))]
    assert reverse("soccer:next_matches", args=[t.slug]) in card
    assert reverse("soccer:league_next_matches", args=[t.slug, soccer.abbrev]) in card
    assert reverse("soccer:league_next_matches", args=[t.slug, rescue.abbrev]) not in card


def test_a_public_tournament_without_soccer_has_no_next_matches(client, public_tournament):
    LeagueFactory(tournament=public_tournament, abbrev="RL", league_type="rescue")
    html = client.get(_url(public_tournament)).content.decode()
    assert reverse("soccer:next_matches", args=[public_tournament.slug]) not in html


def test_a_private_tournament_page_has_no_displays(client_for, tournament):
    LeagueFactory(tournament=tournament, abbrev="SV")
    html = client_for("referee").get(_url(tournament)).content.decode()
    assert 'id="displays-title"' not in html
