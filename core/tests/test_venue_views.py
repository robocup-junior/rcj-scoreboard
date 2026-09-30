import datetime

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import Venue
from core.nav import append_next
from core.tests.factories import LeagueFactory, TournamentFactory, VenueFactory
from core.views import venue as venue_views
from soccer.models import VenueAvailability
from soccer.tests.factories import VenueAvailabilityFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db

BACK = "/back/to/autoplace/"
BACK_ENCODED = "next=%2Fback%2Fto%2Fautoplace%2F"
VENUE_DATA = {"name": "Field 01", "short_name": "F1"}


def _url(name, league, venue=None, window=None):
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev}
    if venue is not None:
        kwargs["pk"] = venue.pk
    if window is not None:
        kwargs["aid"] = window.pk
    return reverse(f"tournament:{name}", kwargs=kwargs)


def _pinned_venue(league, **kwargs):
    venue = VenueFactory(tournament=league.tournament, **kwargs)
    venue.leagues.set([league])
    return venue


def _window_data(date, **extra):
    return {"date": date.isoformat(), "starts_at": "09:00", "ends_at": "12:00", **extra}


@pytest.fixture
def venue(league):
    return _pinned_venue(league, name="Main Pitch")


@pytest.fixture
def window(venue):
    return VenueAvailabilityFactory(venue=venue)


def test_read_views_visibility(client_for, league, venue):
    for url in (_url("venue_list", league), _url("venue_detail", league, venue)):
        assert_access(client_for, url, anon=404, viewer=404, editor=200, host=200)


def test_read_views_public_to_anon(client, public_tournament, league, venue):
    for url in (_url("venue_list", league), _url("venue_detail", league, venue)):
        response = client.get(url)
        assert response.status_code == 200
        assert b"Main Pitch" in response.content


@pytest.mark.parametrize(
    "name,with_venue,with_window",
    [
        ("venue_create", False, False),
        ("venue_edit", True, False),
        ("venue_delete", True, False),
        ("availability_create", True, False),
        ("availability_edit", True, True),
        ("availability_delete", True, True),
    ],
)
def test_mutating_views_are_host_only(client_for, league, window, name, with_venue, with_window):
    url = _url(name, league, window.venue if with_venue else None, window if with_window else None)
    assert_access(client_for, url, anon=404, viewer=404, editor=403, host=200, region_admin=200)
    assert_access(client_for, url, method="post", editor=403)


@pytest.mark.parametrize("name", ["venue_delete", "availability_delete"])
def test_http_delete_is_rejected(host_client, league, window, name):
    wid = window if name == "availability_delete" else None
    assert host_client.delete(_url(name, league, window.venue, wid)).status_code == 405


def test_list_shows_only_this_leagues_venues(host_client, tournament, league, venue):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    VenueFactory(tournament=tournament, name="Universal")
    _pinned_venue(vis, name="VIS Field")
    body = host_client.get(_url("venue_list", league)).content
    assert b"Main Pitch" in body
    assert b"Universal" not in body
    assert b"VIS Field" not in body


def test_other_league_venue_and_window_404(host_client, tournament, league, venue):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    assert host_client.get(_url("venue_detail", league, _pinned_venue(vis))).status_code == 404
    other_window = VenueAvailabilityFactory(venue=_pinned_venue(league, name="B"))
    url = _url("availability_edit", league, venue, other_window)
    assert host_client.get(url).status_code == 404


def test_create_pins_league_and_redirects_to_list(host_client, tournament, league):
    response = host_client.post(_url("venue_create", league), VENUE_DATA)
    assert response.url == _url("venue_list", league)
    venue = tournament.venues.get(name="Field 01")
    assert list(venue.leagues.values_list("pk", flat=True)) == [league.pk]


def test_create_duplicate_name_is_a_form_error(host_client, tournament, league):
    VenueFactory(tournament=tournament, name="Field 01")
    response = host_client.post(_url("venue_create", league), VENUE_DATA)
    assert response.status_code == 200
    assert response.context["form"].non_field_errors()


def test_update_keeps_multi_league_membership(host_client, tournament, league):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    venue = VenueFactory(tournament=tournament, name="Shared 1")
    venue.leagues.set([league, vis])
    data = {"name": "Shared 2", "short_name": "S2"}
    response = host_client.post(_url("venue_edit", league, venue), data)
    assert response.status_code == 302
    venue.refresh_from_db()
    assert venue.name == "Shared 2"
    assert set(venue.leagues.values_list("pk", flat=True)) == {league.pk, vis.pk}


def test_delete_cascades_availability(host_client, league, window):
    venue_pk = window.venue.pk
    response = host_client.post(_url("venue_delete", league, window.venue))
    assert response.url == _url("venue_list", league)
    assert not Venue.objects.filter(pk=venue_pk).exists()
    assert not VenueAvailability.objects.filter(venue_id=venue_pk).exists()


def test_delete_of_a_row_that_vanished_under_the_lock_is_a_404(
    host_client, league, venue, monkeypatch
):
    # SQLite ignores select_for_update, so this covers the vanished-row path, not a lock wait.
    real = venue_views.VenueDeleteView.get_object

    def get_then_lose_the_race(self, queryset=None):
        obj = real(self, queryset)
        Venue.objects.filter(pk=obj.pk).delete()
        return obj

    monkeypatch.setattr(venue_views.VenueDeleteView, "get_object", get_then_lose_the_race)

    response = host_client.post(_url("venue_delete", league, venue))

    assert response.status_code == 404


@pytest.mark.parametrize("offset_days,warns", [(0, False), (5, True)])
def test_availability_create_warns_outside_range(
    host_client, tournament, league, venue, offset_days, warns
):
    date = tournament.start_date + datetime.timedelta(days=offset_days)
    response = host_client.post(_url("availability_create", league, venue), _window_data(date))
    assert response.url == _url("venue_detail", league, venue)
    assert venue.availability.count() == 1
    warnings = [m for m in get_messages(response.wsgi_request) if m.level_tag == "warning"]
    assert len(warnings) == int(warns)
    if warns:
        assert "outside the tournament window" in str(warnings[0])


def test_availability_update_and_delete(host_client, tournament, league, venue, window):
    data = {"date": tournament.start_date.isoformat(), "starts_at": "10:00", "ends_at": "11:30"}
    response = host_client.post(_url("availability_edit", league, venue, window), data)
    assert response.url == _url("venue_detail", league, venue)
    window.refresh_from_db()
    assert (window.starts_at, window.ends_at) == (datetime.time(10, 0), datetime.time(11, 30))
    response = host_client.post(_url("availability_delete", league, venue, window))
    assert response.url == _url("venue_detail", league, venue)
    assert not VenueAvailability.objects.filter(pk=window.pk).exists()


@pytest.fixture
def stolen(league):
    """A foreign-tournament venue wrongly linked to ``league`` (the signal guard bypassed)."""
    venue = VenueFactory(tournament=TournamentFactory(), name="Stolen Field")
    Venue.leagues.through.objects.create(venue=venue, league=league)
    return venue


def test_cross_tournament_venue_is_invisible(host_client, tournament, league, stolen):
    window = VenueAvailabilityFactory(venue=stolen)
    original_starts = window.starts_at
    assert b"Stolen Field" not in host_client.get(_url("venue_list", league)).content
    assert host_client.get(_url("venue_detail", league, stolen)).status_code == 404
    posts = {
        "venue_edit": (None, {"name": "Hijacked 1", "short_name": "H1"}),
        "venue_delete": (None, {}),
        "availability_create": (None, _window_data(tournament.start_date)),
        "availability_edit": (window, _window_data(tournament.start_date, starts_at="10:00")),
        "availability_delete": (window, {}),
    }
    for name, (aid, data) in posts.items():
        assert host_client.post(_url(name, league, stolen, aid), data).status_code == 404, name
    stolen.refresh_from_db()
    assert stolen.name == "Stolen Field"
    assert stolen.tournament_id != tournament.pk
    window.refresh_from_db()
    assert window.starts_at == original_starts
    assert stolen.availability.count() == 1


@pytest.mark.parametrize(
    "next_value,expect_detail", [(None, False), (BACK, True), ("https://evil.com", False)]
)
def test_venue_create_carries_safe_next_to_detail(
    host_client, tournament, league, next_value, expect_detail
):
    data = VENUE_DATA | ({"next": next_value} if next_value else {})
    response = host_client.post(_url("venue_create", league), data)
    if expect_detail:
        venue = tournament.venues.get(name="Field 01")
        assert response.url.startswith(_url("venue_detail", league, venue))
        assert BACK_ENCODED in response.url
    else:
        assert response.url == _url("venue_list", league)


def test_venue_update_carries_next_to_detail(host_client, league, venue):
    data = {"name": "Renamed 2", "short_name": "RN2", "next": BACK}
    response = host_client.post(_url("venue_edit", league, venue), data)
    assert response.url.startswith(_url("venue_detail", league, venue))
    assert BACK_ENCODED in response.url


@pytest.mark.parametrize("next_value,expected", [(BACK, BACK), ("//evil.com/phish", None)])
def test_availability_create_consumes_safe_next(
    host_client, tournament, league, venue, next_value, expected
):
    data = _window_data(tournament.start_date, next=next_value)
    response = host_client.post(_url("availability_create", league, venue), data)
    assert response.url == (expected or _url("venue_detail", league, venue))


def test_list_and_detail_links_carry_next(host_client, league, venue):
    response = host_client.get(_url("venue_list", league), {"next": BACK})
    assert response.context["next_url"] == BACK
    assert f'href="{BACK}"'.encode() in response.content
    assert f"{_url('venue_detail', league, venue)}?next={BACK}".encode() in response.content
    assert f"{_url('venue_create', league)}?next={BACK}".encode() in response.content
    response = host_client.get(_url("venue_detail", league, venue), {"next": BACK})
    assert response.context["next_url"] == BACK
    add_window = _url("availability_create", league, venue)
    assert f"{add_window}?next={BACK}".encode() in response.content


@pytest.mark.parametrize(("role", "linked"), [("host", True), ("editor", False)])
def test_detail_empty_state_links_hosts_to_add_a_window(client_for, league, venue, role, linked):
    body = client_for(role).get(_url("venue_detail", league, venue), {"next": BACK}).content
    assert b"No availability yet." in body
    add_window = f'<a href="{_url("availability_create", league, venue)}?next={BACK}">'
    assert (f"{add_window}Add at least one window</a>".encode() in body) is linked


def test_form_pages_handle_next(host_client, league, venue):
    response = host_client.get(_url("availability_create", league, venue))
    assert b'value="None"' not in response.content
    assert b'name="next"' not in response.content
    response = host_client.get(_url("venue_create", league), {"next": BACK})
    assert append_next(_url("venue_list", league), BACK).encode() in response.content
    assert f'name="next" value="{BACK}"'.encode() in response.content
