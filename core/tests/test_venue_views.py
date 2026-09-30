import datetime

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import Venue
from core.nav import append_next
from core.tests.factories import LeagueFactory, StageFactory, TournamentFactory, VenueFactory
from core.views import venue as venue_views
from soccer.models import Match, VenueAvailability
from soccer.tests.factories import MatchFactory, VenueAvailabilityFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db

BACK = "/back/to/autoplace/"
BACK_ENCODED = "next=%2Fback%2Fto%2Fautoplace%2F"
VENUE_DATA = {"name": "Field 01", "short_name": "F1"}
START = datetime.datetime(2026, 7, 1, 10, 0, tzinfo=datetime.UTC)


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


def test_list_shows_this_leagues_shared_and_universal_venues(
    host_client, tournament, league, venue
):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    VenueFactory(tournament=tournament, name="Universal 1")
    shared = VenueFactory(tournament=tournament, name="Shared 1")
    shared.leagues.set([league, vis])
    _pinned_venue(vis, name="VIS Field")
    response = host_client.get(_url("venue_list", league))
    names = [v.name for v in response.context["venues"]]
    assert names == ["Main Pitch", "Shared 1", "Universal 1"]
    body = response.content.decode()
    assert "VIS Field" not in body
    assert "All leagues" in body
    assert "Shared: IR, VIS" in body


@pytest.mark.parametrize(
    "name", ["venue_detail", "venue_edit", "availability_create", "availability_edit"]
)
def test_shared_and_universal_venues_resolve_under_each_league(
    host_client, tournament, league, name
):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    shared = VenueFactory(tournament=tournament, name="Shared 1")
    shared.leagues.set([league, vis])
    universal = VenueFactory(tournament=tournament, name="Universal 1")
    for v in (shared, universal):
        window = VenueAvailabilityFactory(venue=v) if name == "availability_edit" else None
        for lg in (league, vis):
            assert host_client.get(_url(name, lg, v, window)).status_code == 200


def test_other_league_venue_and_window_404(host_client, tournament, league, venue):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    assert host_client.get(_url("venue_detail", league, _pinned_venue(vis))).status_code == 404
    other_window = VenueAvailabilityFactory(venue=_pinned_venue(league, name="B"))
    url = _url("availability_edit", league, venue, other_window)
    assert host_client.get(url).status_code == 404


def test_other_tournament_universal_venue_404(host_client, league):
    foreign = VenueFactory(tournament=TournamentFactory(), name="Foreign 1")
    assert host_client.get(_url("venue_detail", league, foreign)).status_code == 404
    assert b"Foreign 1" not in host_client.get(_url("venue_list", league)).content


def test_create_form_defaults_to_this_league(host_client, league):
    form = host_client.get(_url("venue_create", league)).context["form"]
    assert form["leagues"].value() == [league.pk]


def test_create_pins_league_and_redirects_to_list(host_client, tournament, league):
    response = host_client.post(_url("venue_create", league), VENUE_DATA | {"leagues": league.pk})
    assert response.url == _url("venue_list", league)
    venue = tournament.venues.get(name="Field 01")
    assert list(venue.leagues.values_list("pk", flat=True)) == [league.pk]


def test_create_with_no_leagues_is_universal(host_client, tournament, league):
    host_client.post(_url("venue_create", league), VENUE_DATA)
    assert not tournament.venues.get(name="Field 01").leagues.exists()


def test_venue_moved_out_of_url_league_redirects_to_list(host_client, tournament, league, venue):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    data = {"name": "Moved 1", "short_name": "M1", "leagues": vis.pk, "next": BACK}
    response = host_client.post(_url("venue_edit", league, venue), data)
    assert response.url == append_next(_url("venue_list", league), BACK)
    data = VENUE_DATA | {"leagues": vis.pk, "next": BACK}
    response = host_client.post(_url("venue_create", league), data)
    assert response.url == append_next(_url("venue_list", league), BACK)


def test_venue_saved_outside_url_league_says_where_it_went(host_client, tournament, league):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    response = host_client.post(
        _url("venue_create", league), VENUE_DATA | {"leagues": vis.pk}, follow=True
    )
    (msg,) = get_messages(response.wsgi_request)
    assert "not used by IR" in str(msg) and "VIS" in str(msg)


def test_create_duplicate_name_is_a_form_error(host_client, tournament, league):
    VenueFactory(tournament=tournament, name="Field 01")
    response = host_client.post(_url("venue_create", league), VENUE_DATA)
    assert response.status_code == 200
    assert response.context["form"].non_field_errors()


def test_update_keeps_multi_league_membership(host_client, tournament, league):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    venue = VenueFactory(tournament=tournament, name="Shared 1")
    venue.leagues.set([league, vis])
    form = host_client.get(_url("venue_edit", vis, venue)).context["form"]
    assert set(form["leagues"].value()) == {league.pk, vis.pk}
    data = {"name": "Shared 2", "short_name": "S2", "leagues": [league.pk, vis.pk]}
    response = host_client.post(_url("venue_edit", vis, venue), data)
    assert response.status_code == 302
    venue.refresh_from_db()
    assert venue.name == "Shared 2"
    assert set(venue.leagues.values_list("pk", flat=True)) == {league.pk, vis.pk}


def test_update_with_no_leagues_makes_a_pinned_venue_universal(host_client, league, venue):
    data = {"name": "Main Pitch 1", "short_name": "MP1"}
    assert host_client.post(_url("venue_edit", league, venue), data).status_code == 302
    assert not venue.leagues.exists()


def test_update_cannot_drop_a_league_with_placed_matches(host_client, tournament, league):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    shared = VenueFactory(tournament=tournament, name="Shared 1")
    shared.leagues.set([league, vis])
    MatchFactory(stage=StageFactory(league=vis), venue=shared, scheduled_start=START)
    data = {"name": "Shared 1", "short_name": "S1", "leagues": league.pk}
    response = host_client.post(_url("venue_edit", league, shared), data)
    assert response.status_code == 200
    assert "VIS" in str(response.context["form"].errors["leagues"])
    assert set(shared.leagues.all()) == {league, vis}


def test_delete_of_a_shared_venue_warns_it_affects_every_league(host_client, tournament, league):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    universal = VenueFactory(tournament=tournament, name="Universal 1")
    shared = VenueFactory(tournament=tournament, name="Shared 1")
    shared.leagues.set([league, vis])
    warning = host_client.get(_url("venue_delete", league, universal)).context["confirm_warning"]
    assert "shared (all leagues)" in warning
    warning = host_client.get(_url("venue_delete", league, shared)).context["confirm_warning"]
    assert "shared (IR, VIS)" in warning
    response = host_client.get(_url("venue_delete", league, _pinned_venue(league)))
    assert "shared" not in response.context["confirm_warning"]


def test_delete_warns_about_placed_matches_per_league(host_client, tournament, league):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    universal = VenueFactory(tournament=tournament, name="Universal 1")
    for lg, n in ((league, 1), (vis, 2)):
        MatchFactory.create_batch(
            n, stage=StageFactory(league=lg), venue=universal, scheduled_start=START
        )
    MatchFactory(stage=StageFactory(league=vis), venue=universal)  # unplaced
    MatchFactory(
        stage=StageFactory(league=vis),
        venue=universal,
        scheduled_start=START,
        status=Match.Status.CANCELLED,
    )
    warning = host_client.get(_url("venue_delete", league, universal)).context["confirm_warning"]
    assert "3 scheduled match(es) will lose their venue (IR: 1, VIS: 2)" in warning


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


def test_form_pages_handle_next(host_client, league, venue):
    response = host_client.get(_url("availability_create", league, venue))
    assert b'value="None"' not in response.content
    assert b'name="next"' not in response.content
    response = host_client.get(_url("venue_create", league), {"next": BACK})
    assert append_next(_url("venue_list", league), BACK).encode() in response.content
    assert f'name="next" value="{BACK}"'.encode() in response.content
