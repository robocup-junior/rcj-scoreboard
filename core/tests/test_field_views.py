import datetime

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import Field, Tournament
from core.nav import append_next
from core.tests.factories import FieldFactory, LeagueFactory, TournamentFactory
from core.views import field as field_views
from core.views.field import MAX_FILL_DAYS
from soccer.models import FieldAvailability
from soccer.tests.factories import FieldAvailabilityFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db

BACK = "/back/to/autoplace/"
BACK_ENCODED = "next=%2Fback%2Fto%2Fautoplace%2F"
FIELD_DATA = {"name": "Field 01", "short_name": "F1"}


def _url(name, league, field=None, window=None):
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev}
    if field is not None:
        kwargs["pk"] = field.pk
    if window is not None:
        kwargs["aid"] = window.pk
    return reverse(f"tournament:{name}", kwargs=kwargs)


def _pinned_field(league, **kwargs):
    field = FieldFactory(tournament=league.tournament, **kwargs)
    field.leagues.set([league])
    return field


def _window_data(date, **extra):
    return {"date": date.isoformat(), "starts_at": "09:00", "ends_at": "12:00", **extra}


@pytest.fixture
def field(league):
    return _pinned_field(league, name="Main Pitch")


@pytest.fixture
def window(field):
    return FieldAvailabilityFactory(field=field)


def test_read_views_visibility(client_for, league, field):
    for url in (_url("field_list", league), _url("field_detail", league, field)):
        assert_access(client_for, url, anon=404, viewer=404, editor=200, host=200)


def test_read_views_public_to_anon(client, public_tournament, league, field):
    for url in (_url("field_list", league), _url("field_detail", league, field)):
        response = client.get(url)
        assert response.status_code == 200
        assert b"Main Pitch" in response.content


@pytest.mark.parametrize(
    "name,with_field,with_window",
    [
        ("field_create", False, False),
        ("field_edit", True, False),
        ("field_delete", True, False),
        ("availability_create", True, False),
        ("availability_edit", True, True),
        ("availability_delete", True, True),
    ],
)
def test_mutating_views_are_host_only(client_for, league, window, name, with_field, with_window):
    url = _url(name, league, window.field if with_field else None, window if with_window else None)
    assert_access(client_for, url, anon=404, viewer=404, editor=403, host=200, region_admin=200)
    assert_access(client_for, url, method="post", editor=403)


@pytest.mark.parametrize("name", ["field_delete", "availability_delete"])
def test_http_delete_is_rejected(host_client, league, window, name):
    wid = window if name == "availability_delete" else None
    assert host_client.delete(_url(name, league, window.field, wid)).status_code == 405


def test_list_shows_only_this_leagues_fields(host_client, tournament, league, field):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    FieldFactory(tournament=tournament, name="Universal")
    _pinned_field(vis, name="VIS Field")
    body = host_client.get(_url("field_list", league)).content
    assert b"Main Pitch" in body
    assert b"Universal" not in body
    assert b"VIS Field" not in body


def test_other_league_field_and_window_404(host_client, tournament, league, field):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    assert host_client.get(_url("field_detail", league, _pinned_field(vis))).status_code == 404
    other_window = FieldAvailabilityFactory(field=_pinned_field(league, name="B"))
    url = _url("availability_edit", league, field, other_window)
    assert host_client.get(url).status_code == 404


def test_create_pins_league_and_redirects_to_list(host_client, tournament, league):
    response = host_client.post(_url("field_create", league), FIELD_DATA)
    assert response.url == _url("field_list", league)
    field = tournament.fields.get(name="Field 01")
    assert list(field.leagues.values_list("pk", flat=True)) == [league.pk]


def test_create_duplicate_name_is_a_form_error(host_client, tournament, league):
    FieldFactory(tournament=tournament, name="Field 01")
    response = host_client.post(_url("field_create", league), FIELD_DATA)
    assert response.status_code == 200
    assert response.context["form"].non_field_errors()


def test_update_keeps_multi_league_membership(host_client, tournament, league):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    field = FieldFactory(tournament=tournament, name="Shared 1")
    field.leagues.set([league, vis])
    data = {"name": "Shared 2", "short_name": "S2"}
    response = host_client.post(_url("field_edit", league, field), data)
    assert response.status_code == 302
    field.refresh_from_db()
    assert field.name == "Shared 2"
    assert set(field.leagues.values_list("pk", flat=True)) == {league.pk, vis.pk}


def test_delete_cascades_availability(host_client, league, window):
    field_pk = window.field.pk
    response = host_client.post(_url("field_delete", league, window.field))
    assert response.url == _url("field_list", league)
    assert not Field.objects.filter(pk=field_pk).exists()
    assert not FieldAvailability.objects.filter(field_id=field_pk).exists()


def test_delete_of_a_row_that_vanished_under_the_lock_is_a_404(
    host_client, league, field, monkeypatch
):
    # SQLite ignores select_for_update, so this covers the vanished-row path, not a lock wait.
    real = field_views.FieldDeleteView.get_object

    def get_then_lose_the_race(self, queryset=None):
        obj = real(self, queryset)
        Field.objects.filter(pk=obj.pk).delete()
        return obj

    monkeypatch.setattr(field_views.FieldDeleteView, "get_object", get_then_lose_the_race)

    response = host_client.post(_url("field_delete", league, field))

    assert response.status_code == 404


@pytest.mark.parametrize("offset_days,warns", [(0, False), (5, True)])
def test_availability_create_warns_outside_range(
    host_client, tournament, league, field, offset_days, warns
):
    date = tournament.start_date + datetime.timedelta(days=offset_days)
    response = host_client.post(_url("availability_create", league, field), _window_data(date))
    assert response.url == _url("field_detail", league, field)
    assert field.availability.count() == 1
    warnings = [m for m in get_messages(response.wsgi_request) if m.level_tag == "warning"]
    assert len(warnings) == int(warns)
    if warns:
        assert "outside the tournament window" in str(warnings[0])


def test_availability_update_and_delete(host_client, tournament, league, field, window):
    data = {"date": tournament.start_date.isoformat(), "starts_at": "10:00", "ends_at": "11:30"}
    response = host_client.post(_url("availability_edit", league, field, window), data)
    assert response.url == _url("field_detail", league, field)
    window.refresh_from_db()
    assert (window.starts_at, window.ends_at) == (datetime.time(10, 0), datetime.time(11, 30))
    response = host_client.post(_url("availability_delete", league, field, window))
    assert response.url == _url("field_detail", league, field)
    assert not FieldAvailability.objects.filter(pk=window.pk).exists()


@pytest.fixture
def stolen(league):
    """A foreign-tournament field wrongly linked to ``league`` (the signal guard bypassed)."""
    field = FieldFactory(tournament=TournamentFactory(), name="Stolen Field")
    Field.leagues.through.objects.create(field=field, league=league)
    return field


def test_cross_tournament_field_is_invisible(host_client, tournament, league, stolen):
    window = FieldAvailabilityFactory(field=stolen)
    original_starts = window.starts_at
    assert b"Stolen Field" not in host_client.get(_url("field_list", league)).content
    assert host_client.get(_url("field_detail", league, stolen)).status_code == 404
    posts = {
        "field_edit": (None, {"name": "Hijacked 1", "short_name": "H1"}),
        "field_delete": (None, {}),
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
def test_field_create_carries_safe_next_to_detail(
    host_client, tournament, league, next_value, expect_detail
):
    data = FIELD_DATA | ({"next": next_value} if next_value else {})
    response = host_client.post(_url("field_create", league), data)
    if expect_detail:
        field = tournament.fields.get(name="Field 01")
        assert response.url.startswith(_url("field_detail", league, field))
        assert BACK_ENCODED in response.url
    else:
        assert response.url == _url("field_list", league)


def test_field_update_carries_next_to_detail(host_client, league, field):
    data = {"name": "Renamed 2", "short_name": "RN2", "next": BACK}
    response = host_client.post(_url("field_edit", league, field), data)
    assert response.url.startswith(_url("field_detail", league, field))
    assert BACK_ENCODED in response.url


@pytest.mark.parametrize("next_value,expected", [(BACK, BACK), ("//evil.com/phish", None)])
def test_availability_create_consumes_safe_next(
    host_client, tournament, league, field, next_value, expected
):
    data = _window_data(tournament.start_date, next=next_value)
    response = host_client.post(_url("availability_create", league, field), data)
    assert response.url == (expected or _url("field_detail", league, field))


def test_list_and_detail_links_carry_next(host_client, league, field):
    response = host_client.get(_url("field_list", league), {"next": BACK})
    assert response.context["next_url"] == BACK
    assert f'href="{BACK}"'.encode() in response.content
    assert f"{_url('field_detail', league, field)}?next={BACK}".encode() in response.content
    assert f"{_url('field_create', league)}?next={BACK}".encode() in response.content
    response = host_client.get(_url("field_detail", league, field), {"next": BACK})
    assert response.context["next_url"] == BACK
    add_window = _url("availability_create", league, field)
    assert f"{add_window}?next={BACK}".encode() in response.content


def test_form_pages_handle_next(host_client, league, field):
    response = host_client.get(_url("availability_create", league, field))
    assert b'value="None"' not in response.content
    # Below the top bar, whose match-code jump always carries its own ``next``.
    assert b'name="next"' not in response.content.split(b"</header>", 1)[1]
    response = host_client.get(_url("field_create", league), {"next": BACK})
    assert append_next(_url("field_list", league), BACK).encode() in response.content
    assert f'name="next" value="{BACK}"'.encode() in response.content


# --- fill availability from the time window ---------------------------------

NINE, FIVE_PM = datetime.time(9), datetime.time(17)


def _set_window(obj, starts_at=NINE, ends_at=FIVE_PM):
    type(obj).objects.filter(pk=obj.pk).update(day_starts_at=starts_at, day_ends_at=ends_at)


def _message(response):
    [message] = get_messages(response.wsgi_request)
    return str(message)


def _windows(field):
    return list(field.availability.order_by("date").values_list("date", "starts_at", "ends_at"))


def test_fill_is_host_only_and_post_only(client_for, tournament, league, field):
    _set_window(tournament)
    url = _url("field_fill_availability", league)
    assert_access(client_for, url, method="post", anon=404, viewer=404, editor=403, host=302)
    assert client_for("host").get(url).status_code == 405


def test_fill_adds_the_window_on_every_tournament_day(host_client, tournament, league, field):
    _set_window(tournament)
    days = [tournament.start_date + datetime.timedelta(days=n) for n in range(3)]
    response = host_client.post(_url("field_fill_availability", league))
    assert response.url == _url("field_list", league)
    assert _windows(field) == [(day, NINE, FIVE_PM) for day in days]
    assert _message(response) == "Added 3 availability window(s) of 09:00-17:00."


def test_fill_skips_field_days_with_a_window_and_is_safe_to_repeat(
    host_client, tournament, league, field
):
    _set_window(tournament)
    other = _pinned_field(league, name="Field 2")
    FieldAvailabilityFactory(
        field=field, date=tournament.start_date, starts_at=datetime.time(8), ends_at=NINE
    )
    url = _url("field_fill_availability", league)
    response = host_client.post(url)
    assert field.availability.count() == 3  # the hand-made window plus two filled days
    assert other.availability.count() == 3
    assert "Skipped 1 field-day(s)" in _message(response)

    host_client.post(url)
    assert FieldAvailability.objects.filter(field__in=[field, other]).count() == 6


def test_fill_uses_the_league_override_and_only_this_league_s_fields(
    host_client, tournament, league, field
):
    _set_window(tournament)
    _set_window(league, datetime.time(10), datetime.time(12))
    vis_field = _pinned_field(LeagueFactory(tournament=tournament, abbrev="VIS"), name="VIS 1")
    universal = FieldFactory(tournament=tournament, name="Universal 1")
    host_client.post(_url("field_fill_availability", league))
    assert {window[1:] for window in _windows(field)} == {(datetime.time(10), datetime.time(12))}
    assert not vis_field.availability.exists()
    assert not universal.availability.exists()


@pytest.mark.parametrize(
    ("extra_days", "filled"), [(MAX_FILL_DAYS - 1, True), (MAX_FILL_DAYS, False)]
)
def test_fill_refuses_a_tournament_longer_than_the_cap(
    host_client, tournament, league, field, extra_days, filled
):
    _set_window(tournament)
    Tournament.objects.filter(pk=tournament.pk).update(
        end_date=tournament.start_date + datetime.timedelta(days=extra_days)
    )
    response = host_client.post(_url("field_fill_availability", league))
    assert response.url == _url("field_list", league)
    assert field.availability.count() == (MAX_FILL_DAYS if filled else 0)
    if not filled:
        assert _message(response) == (
            f"This tournament runs {MAX_FILL_DAYS + 1} days, and filling works for up to "
            f"{MAX_FILL_DAYS}. Check its dates, or add the windows by hand."
        )


def test_fill_without_a_window_refuses(host_client, league, field):
    response = host_client.post(_url("field_fill_availability", league))
    assert response.url == _url("field_list", league)
    assert not field.availability.exists()
    assert "daily hours" in _message(response)


@pytest.mark.parametrize("has_window", [True, False])
def test_list_shows_the_fill_button_to_hosts(client_for, tournament, league, field, has_window):
    if has_window:
        _set_window(tournament)
    body = client_for("host").get(_url("field_list", league)).content.decode()
    assert "Fill availability from time window" in body
    assert (_url("field_fill_availability", league) in body) is has_window
    assert ("09:00-17:00" in body) is has_window
    assert (
        "Fill availability"
        not in client_for("editor").get(_url("field_list", league)).content.decode()
    )
