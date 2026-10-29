"""The tournament-level Fields page (#377 part A): every field, whichever league uses it."""

import datetime

import pytest
from django.contrib.messages import get_messages
from django.urls import reverse

from core.models import Field
from core.tests.factories import FieldFactory, LeagueFactory, StageFactory, TournamentFactory
from soccer.models import FieldAvailability
from soccer.tests.factories import FieldAvailabilityFactory, MatchFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db

BACK = "/back/to/autoplace/"


def _url(name, tournament, field=None, window=None):
    kwargs = {"slug": tournament.slug}
    if field is not None:
        kwargs["pk"] = field.pk
    if window is not None:
        kwargs["aid"] = window.pk
    return reverse(f"tournament:{name}", kwargs=kwargs)


def _data(*leagues, **extra):
    scope = (
        {"scope": "listed", "leagues": [lg.pk for lg in leagues]} if leagues else {"scope": "any"}
    )
    return {"name": "Table 5", "short_name": "T5", "table_type": "1v1", **scope, **extra}


@pytest.fixture
def vis(tournament):
    return LeagueFactory(tournament=tournament, abbrev="VIS", name="Vision")


def test_list_shows_every_field_of_the_tournament_in_number_order(
    host_client, tournament, league, vis
):
    ir = FieldFactory(tournament=tournament, name="Table 10", table_type="2v2")
    ir.leagues.set([league])
    seir = FieldFactory(tournament=tournament, name="Table 2", table_type="1v1")
    seir.leagues.set([vis])
    FieldFactory(tournament=tournament, name="Table 1")
    FieldFactory(tournament=TournamentFactory(), name="Foreign 1")
    FieldAvailabilityFactory.create_batch(2, field=seir)

    response = host_client.get(_url("field_list_all", tournament))

    fields = response.context["fields"]
    assert [f.name for f in fields] == ["Table 1", "Table 2", "Table 10"]
    assert {f.name: f.availability_count for f in fields}["Table 2"] == 2
    html = response.content.decode()
    assert "Foreign 1" not in html
    assert '<span class="badge text-bg-secondary">2v2</span>' in html
    assert "Any league" in html


def test_reads_follow_the_tournaments_visibility(client_for, client, public_tournament, league):
    field = FieldFactory(tournament=public_tournament, name="Table 1")
    for url in (
        _url("field_list_all", public_tournament),
        _url("field_detail_all", public_tournament, field),
    ):
        assert client.get(url).status_code == 200


def test_reads_of_a_private_tournament_need_login(client_for, tournament, league):
    field = FieldFactory(tournament=tournament)
    for url in (_url("field_list_all", tournament), _url("field_detail_all", tournament, field)):
        assert_access(client_for, url, anon=404, viewer=200, scorer=200, host=200)


@pytest.mark.parametrize(
    "name,with_field,with_window",
    [
        ("field_create_all", False, False),
        ("field_edit_all", True, False),
        ("field_delete_all", True, False),
        ("field_availability_create_all", True, False),
        ("field_availability_edit_all", True, True),
        ("field_availability_delete_all", True, True),
    ],
)
def test_writes_are_host_only(client_for, tournament, league, name, with_field, with_window):
    window = FieldAvailabilityFactory(field=FieldFactory(tournament=tournament))
    url = _url(
        name, tournament, window.field if with_field else None, window if with_window else None
    )
    assert_access(client_for, url, anon=404, viewer=403, scorer=403, host=200, region_admin=200)
    assert_access(client_for, url, method="post", scorer=403)


def test_create_without_a_league_saves_type_and_leagues(host_client, tournament, league, vis):
    page = host_client.get(_url("field_create_all", tournament))
    assert page.status_code == 200
    form = page.context["form"]
    assert form["scope"].initial == "any"
    assert page.context["form_title"] == "New field"

    response = host_client.post(_url("field_create_all", tournament), _data(league, vis))

    assert response.url == _url("field_list_all", tournament)
    table = Field.objects.get(name="Table 5")
    assert (table.tournament, table.table_type) == (tournament, "1v1")
    assert set(table.leagues.all()) == {league, vis}
    assert list(get_messages(response.wsgi_request)) == []


def test_create_carries_next_to_the_tournament_detail(host_client, tournament):
    response = host_client.post(_url("field_create_all", tournament), _data(next=BACK))
    table = Field.objects.get(name="Table 5")
    assert response.url.startswith(_url("field_detail_all", tournament, table))
    assert "next=%2Fback%2Fto%2Fautoplace%2F" in response.url


def test_create_with_a_clashing_name_is_a_form_error(host_client, tournament):
    FieldFactory(tournament=tournament, name="Table 5")
    response = host_client.post(_url("field_create_all", tournament), _data())
    assert response.status_code == 400
    assert Field.objects.filter(tournament=tournament).count() == 1


def test_edit_changes_type_and_leagues_for_a_field_of_any_league(
    host_client, tournament, league, vis
):
    table = FieldFactory(tournament=tournament, name="Table 3")
    table.leagues.set([vis])
    response = host_client.post(
        _url("field_edit_all", tournament, table),
        _data(league, name="Table 3", short_name="T3", table_type="2v2"),
    )
    assert response.url == _url("field_detail_all", tournament, table)
    table.refresh_from_db()
    assert table.table_type == "2v2"
    assert list(table.leagues.all()) == [league]
    # No league page to leave: no "it moved" message.
    assert list(get_messages(response.wsgi_request)) == []


def test_edit_still_refuses_taking_a_league_off_a_field_with_unplayed_matches(
    host_client, tournament, league, vis
):
    table = FieldFactory(tournament=tournament, name="Table 3")
    table.leagues.set([league, vis])
    MatchFactory(stage=StageFactory(league=vis), field=table)
    response = host_client.post(
        _url("field_edit_all", tournament, table),
        _data(league, name="Table 3", short_name="T3"),
    )
    assert response.status_code == 400
    assert "unplayed" in response.content.decode()
    assert set(table.leagues.all()) == {league, vis}


def test_delete_removes_the_field(host_client, tournament):
    table = FieldFactory(tournament=tournament)
    page = host_client.get(_url("field_delete_all", tournament, table))
    assert "Delete field" in page.context["confirm_heading"]
    response = host_client.post(_url("field_delete_all", tournament, table))
    assert response.url == _url("field_list_all", tournament)
    assert not Field.objects.filter(pk=table.pk).exists()


def test_another_tournaments_field_is_a_404(host_client, tournament):
    foreign = FieldFactory(tournament=TournamentFactory(), name="Foreign 1")
    window = FieldAvailabilityFactory(field=foreign)
    for name, aid in [
        ("field_detail_all", None),
        ("field_edit_all", None),
        ("field_delete_all", None),
        ("field_availability_create_all", None),
        ("field_availability_edit_all", window),
        ("field_availability_delete_all", window),
    ]:
        assert host_client.get(_url(name, tournament, foreign, aid)).status_code == 404, name


def test_windows_are_added_edited_and_deleted_from_the_tournament_page(host_client, tournament):
    table = FieldFactory(tournament=tournament)
    day = tournament.start_date
    data = {"date": day.isoformat(), "starts_at": "09:00", "ends_at": "12:00"}
    response = host_client.post(
        _url("field_availability_create_all", tournament, table), {**data, "next": BACK}
    )
    assert response.url == BACK
    window = table.availability.get()
    response = host_client.post(_url("field_availability_create_all", tournament, table), data)
    assert response.url == _url("field_detail_all", tournament, table)
    response = host_client.post(
        _url("field_availability_edit_all", tournament, table, window),
        {**data, "starts_at": "10:00"},
    )
    assert response.url == _url("field_detail_all", tournament, table)
    window.refresh_from_db()
    assert window.starts_at == datetime.time(10, 0)
    response = host_client.post(_url("field_availability_delete_all", tournament, table, window))
    assert response.url == _url("field_detail_all", tournament, table)
    assert FieldAvailability.objects.filter(field=table).count() == 1


def test_detail_links_stay_on_the_tournament_pages(host_client, tournament):
    table = FieldFactory(tournament=tournament)
    window = FieldAvailabilityFactory(field=table)
    html = host_client.get(_url("field_detail_all", tournament, table), {"next": BACK}).content
    html = html.decode()
    assert _url("field_edit_all", tournament, table) + "?next=" in html
    assert _url("field_delete_all", tournament, table) in html
    assert _url("field_availability_create_all", tournament, table) + "?next=" in html
    assert _url("field_availability_edit_all", tournament, table, window) in html


def test_a_league_page_links_to_the_tournament_page(host_client, tournament, league):
    page = host_client.get(
        reverse("tournament:field_list", kwargs={"slug": tournament.slug, "abbrev": league.abbrev})
    )
    assert f'href="{_url("field_list_all", tournament)}"' in page.content.decode()


def test_sidebar_and_dashboard_link_to_the_fields_page(host_client, tournament):
    html = host_client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))
    assert html.content.decode().count(f'href="{_url("field_list_all", tournament)}"') >= 2
