import datetime

import pytest
from django.urls import reverse

from core.models import Field
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory, TournamentFactory
from core.views import field as field_views
from core.web.nav import append_next
from soccer.models import FieldAvailability, Match
from soccer.tests.factories import FieldAvailabilityFactory, MatchFactory
from tests.audit_guard import unlogged_writes
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db

BACK = "/back/to/autoplace/"
BACK_ENCODED = "next=%2Fback%2Fto%2Fautoplace%2F"
FIELD_DATA = {"name": "Field 01", "short_name": "F1"}


def _field_data(*leagues, **extra):
    """A complete field form POST: ``leagues`` ticked, or "Any league" when none."""
    scope = (
        {"scope": "listed", "leagues": [lg.pk for lg in leagues]} if leagues else {"scope": "any"}
    )
    return FIELD_DATA | scope | extra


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


@pytest.fixture
def field(league):
    return _pinned_field(league, name="Main Pitch")


@pytest.fixture
def window(field):
    return FieldAvailabilityFactory(field=field)


def test_read_views_of_a_private_tournament_are_hidden_from_strangers(client_for, league, field):
    for url in (_url("field_list", league), _url("field_detail", league, field)):
        assert_access(client_for, url, anon=404, viewer=404, scorer=200, host=200)


def test_read_views_are_for_linked_people_not_the_public(
    client_for, public_tournament, league, field
):
    for url in (_url("field_list", league), _url("field_detail", league, field)):
        assert_access(client_for, url, anon=404, viewer=404)
        response = client_for("referee").get(url)
        assert response.status_code == 200
        assert b"Main Pitch" in response.content


@pytest.mark.parametrize(
    "name,with_field,with_window",
    [
        ("field_create", False, False),
        ("field_delete", True, False),
    ],
)
def test_mutating_views_are_host_only(client_for, league, window, name, with_field, with_window):
    url = _url(name, league, window.field if with_field else None, window if with_window else None)
    assert_access(client_for, url, anon=404, viewer=404, scorer=403, host=200, region_admin=200)
    assert_access(client_for, url, method="post", scorer=403)


def test_http_delete_is_rejected(host_client, league, window):
    assert host_client.delete(_url("field_delete", league, window.field)).status_code == 405


def test_list_shows_this_leagues_and_shared_fields(host_client, tournament, league, field):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    shared = FieldFactory(tournament=tournament, name="Shared 1")
    FieldAvailabilityFactory.create_batch(2, field=shared)
    _pinned_field(vis, name="VIS Field 1")
    FieldFactory(tournament=TournamentFactory(), name="Foreign 1")
    for lg in (league, vis):
        response = host_client.get(_url("field_list", lg))
        names = {f.name for f in response.context["fields"]}
        assert names - {"Shared 1"} == ({"Main Pitch"} if lg == league else {"VIS Field 1"})
        assert "Shared 1" in names
        assert response.content.decode().count(">Shared</span>") == 1


@pytest.mark.parametrize("name", ["field_detail"])
def test_shared_field_resolves_under_every_league(host_client, tournament, league, name):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    shared = FieldFactory(tournament=tournament, name="Shared 1")
    for lg in (league, vis):
        assert host_client.get(_url(name, lg, shared)).status_code == 200


def test_delete_confirmation_warns_shared_field_and_matches(host_client, tournament, league):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    shared = FieldFactory(tournament=tournament, name="Shared 1")
    MatchFactory.create_batch(2, stage=StageFactory(league=vis), field=shared)
    warning = host_client.get(_url("field_delete", league, shared)).context["confirm_warning"]
    assert "shared by every league in this tournament" in warning
    assert "removes it for all of them" in warning
    shared.leagues.set([vis, league])
    warning = host_client.get(_url("field_delete", league, shared)).context["confirm_warning"]
    assert f"shared by {league.abbrev}, VIS." in warning
    assert "2 match(es) on this field will lose their field" in warning


def test_delete_confirmation_for_league_field(host_client, league, field):
    MatchFactory(stage=StageFactory(league=league), field=field)
    warning = host_client.get(_url("field_delete", league, field)).context["confirm_warning"]
    assert "shared" not in warning
    assert "1 match(es) on this field will lose their field" in warning
    with unlogged_writes("test data: take the match off the field"):
        Match.objects.update(field=None)
    warning = host_client.get(_url("field_delete", league, field)).context["confirm_warning"]
    assert "No matches are scheduled on this field." in warning


def test_editing_a_shared_field_keeps_it_shared(host_client, tournament, league):
    shared = FieldFactory(tournament=tournament, name="Shared 1")
    data = _field_data(name="Shared 2", short_name="S2")
    assert host_client.post(_url("field_edit", league, shared), data).status_code == 302
    assert not shared.leagues.exists()


def test_other_tournament_shared_field_404(host_client, league):
    foreign = FieldFactory(tournament=TournamentFactory(), name="Foreign 1")
    assert host_client.get(_url("field_detail", league, foreign)).status_code == 404


def test_create_stores_the_ticked_league_and_redirects_to_list(host_client, tournament, league):
    response = host_client.post(_url("field_create", league), _field_data(league))
    assert response.url == _url("field_list", league)
    field = tournament.fields.get(name="Field 01")
    assert list(field.leagues.values_list("pk", flat=True)) == [league.pk]


def test_create_duplicate_name_is_a_form_error(host_client, tournament, league):
    FieldFactory(tournament=tournament, name="Field 01")
    response = host_client.post(_url("field_create", league), _field_data(league))
    assert response.status_code == 400
    assert response.context["form"].non_field_errors()
    assert set(response.context["form"].errors) == {"__all__"}


def test_invalid_post_shows_not_saved_summary_linking_each_field(host_client, league):
    response = host_client.post(_url("field_create", league), {"name": "", "short_name": ""})
    html = response.content.decode()

    assert response.status_code == 400
    assert "data-error-summary" in html
    assert "Not saved" in html
    assert '<a href="#id_name" class="alert-link jump-link">' in html


def test_get_renders_no_error_summary(host_client, league):
    response = host_client.get(_url("field_create", league))
    assert "data-error-summary" not in response.content.decode()


def test_editing_round_trips_several_ticked_leagues(host_client, tournament, league):
    vis = LeagueFactory(tournament=tournament, abbrev="VIS")
    field = FieldFactory(tournament=tournament, name="Shared 1")
    field.leagues.set([league, vis])
    data = _field_data(league, vis, name="Shared 2", short_name="S2")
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
    data = _field_data(league, **({"next": next_value} if next_value else {}))
    response = host_client.post(_url("field_create", league), data)
    if expect_detail:
        field = tournament.fields.get(name="Field 01")
        assert response.url.startswith(_url("field_detail", league, field))
        assert BACK_ENCODED in response.url
    else:
        assert response.url == _url("field_list", league)


def test_field_update_carries_next_to_detail(host_client, league, field):
    data = _field_data(league, name="Renamed 2", short_name="RN2", next=BACK)
    response = host_client.post(_url("field_edit", league, field), data)
    assert response.url.startswith(_url("field_detail", league, field))
    assert BACK_ENCODED in response.url


def test_list_and_detail_links_carry_next(host_client, league, field):
    response = host_client.get(_url("field_list", league), {"next": BACK})
    assert response.context["next_url"] == BACK
    assert f'href="{BACK}"'.encode() in response.content
    assert f"{_url('field_detail', league, field)}?next={BACK}".encode() in response.content
    assert f"{_url('field_create', league)}?next={BACK}".encode() in response.content
    response = host_client.get(_url("field_detail", league, field), {"next": BACK})
    assert response.context["next_url"] == BACK


def test_form_pages_handle_next(host_client, league, field):
    response = host_client.get(_url("field_create", league))
    assert b'value="None"' not in response.content
    # Below the top bar, whose match-code jump always carries its own ``next``.
    assert b'name="next"' not in response.content.split(b"</header>", 1)[1]
    response = host_client.get(_url("field_create", league), {"next": BACK})
    assert append_next(_url("field_list", league), BACK).encode() in response.content
    assert f'name="next" value="{BACK}"'.encode() in response.content


# --- fill availability from the time window ---------------------------------

NINE, FIVE_PM = datetime.time(9), datetime.time(17)


def test_the_field_page_has_one_hours_line_that_opens_the_calendar_on_that_table(
    host_client, tournament, league, field
):
    FieldAvailabilityFactory(field=field)
    body = host_client.get(_url("field_detail", league, field)).content.decode()
    calendar = reverse("tournament:calendar", kwargs={"slug": tournament.slug})
    assert "set on the calendar" in body
    assert f'href="{calendar}?tables={field.pk}"' in body
    assert f"Open {field.name} on the calendar" in body
    # No window list, no add-window button, no Windows column on the list.
    assert "Add window" not in body and "Starts" not in body
    assert "Windows" not in host_client.get(_url("field_list", league)).content.decode()
    assert "Fill Hours" not in host_client.get(_url("field_list", league)).content.decode()


def test_the_old_edit_url_redirects_to_the_one_field_page(host_client, client_for, league, field):
    url = _url("field_edit", league, field)
    response = host_client.get(url, {"next": BACK})
    assert response.status_code == 302
    assert response.url == f"{_url('field_detail', league, field)}?{BACK_ENCODED}"
    assert_access(client_for, url, anon=404, viewer=404, scorer=403)


def test_the_field_page_is_the_form_for_a_writer_and_read_only_for_everyone_else(
    host_client, client_for, league, field
):
    detail = _url("field_detail", league, field)
    page = host_client.get(detail)
    assert page.context["read_only"] is False and 'name="name"' in page.content.decode()
    assert _url("field_delete", league, field) in page.content.decode()
    body = client_for("scorer").get(detail)
    html = body.content.decode()
    assert body.context["read_only"] is True
    assert 'name="name"' in html and html.count(" disabled") >= 3  # shown, not editable
    assert "Save" not in html and _url("field_delete", league, field) not in html


def test_saving_on_the_field_page_renames_and_a_reader_may_not(
    host_client, client_for, league, field
):
    detail = _url("field_detail", league, field)
    response = host_client.post(detail, _field_data(league, name="Renamed 3", short_name="R3"))
    assert response.status_code == 302 and response.url == detail
    field.refresh_from_db()
    assert field.name == "Renamed 3"
    forbidden = client_for("scorer").post(detail, _field_data(league, name="Hijack 4"))
    assert forbidden.status_code == 403
    field.refresh_from_db()
    assert field.name == "Renamed 3"
