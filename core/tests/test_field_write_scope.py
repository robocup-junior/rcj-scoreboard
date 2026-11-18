"""Field writes need the fields capability in every league the field serves, on both Fields pages.

A location belongs to one group (soccer fields, rescue fields, ...) and serves only leagues of
that group; a field with no league serves every league of its group. A role covers every league
of the caller's sport, so a committee writes its own sport's fields and only reads the others.

No built-in role holds ``tournament.fields.manage`` below the host today; these tests give the
two committees the capability, which is what makes the league-by-league rule observable.
"""

import dataclasses

import pytest
from django.test import Client
from django.urls import reverse

from core.models import Field
from core.roles import ROLES, Cap
from core.tests.factories import FieldFactory, LeagueFactory
from soccer.models import FieldAvailability
from soccer.tests.factories import FieldAvailabilityFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def committees_hold_the_fields_capability(monkeypatch):
    for key in ("soccer.committee", "rescue.committee"):
        role = ROLES[key]
        monkeypatch.setitem(
            ROLES, key, dataclasses.replace(role, caps=role.caps | {Cap.TOURNAMENT_FIELDS_MANAGE})
        )


@pytest.fixture
def soccer_league(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SIR", name="Soccer IR")


@pytest.fixture
def rescue_league(tournament):
    return LeagueFactory(
        tournament=tournament, abbrev="RL", name="Rescue Line", league_type="rescue"
    )


@pytest.fixture
def soccer_client(tournament):
    client = Client()
    client.force_login(make_caller("soccer.committee", tournament))
    return client


@pytest.fixture
def rescue_client(tournament):
    client = Client()
    client.force_login(make_caller("rescue.committee", tournament))
    return client


def _url(name, tournament, field=None, window=None):
    kwargs = {"slug": tournament.slug}
    if field is not None:
        kwargs["pk"] = field.pk
    if window is not None:
        kwargs["aid"] = window.pk
    return reverse(f"tournament:{name}", kwargs=kwargs)


def _league_url(name, tournament, league, field=None, window=None):
    kwargs = {"slug": tournament.slug, "abbrev": league.abbrev}
    if field is not None:
        kwargs["pk"] = field.pk
    if window is not None:
        kwargs["aid"] = window.pk
    return reverse(f"tournament:{name}", kwargs=kwargs)


def _field(tournament, *leagues, name="Table 1", group="soccer"):
    field = FieldFactory(tournament=tournament, name=name, short_name="T1", group=group)
    field.leagues.set(leagues)
    return field


def _form(*leagues, **extra):
    scope = {"scope": "listed", "leagues": [lg.pk for lg in leagues]}
    return {"name": "Table 1", "short_name": "T1", "table_type": "1v1", **scope, **extra}


def _write_urls(tournament, field):
    FieldAvailabilityFactory(field=field)
    return [
        _url("field_edit_all", tournament, field),
        _url("field_delete_all", tournament, field),
    ]


@pytest.mark.parametrize("serves", ["listed", "any"])
def test_a_committee_cannot_write_another_sports_field(
    soccer_client, tournament, soccer_league, rescue_league, serves
):
    leagues = [rescue_league] if serves == "listed" else []
    field = _field(tournament, *leagues, name="Line A", group="rescue")
    window = FieldAvailabilityFactory(field=field)
    for name in ("field_edit", "field_delete"):
        url = _league_url(name, tournament, rescue_league, field)
        assert soccer_client.get(url).status_code == 403, name
        assert soccer_client.post(url, {"name": "Line B", "scope": "any"}).status_code == 403
    field.refresh_from_db()
    assert field.name == "Line A"
    assert FieldAvailability.objects.filter(pk=window.pk).exists()


def test_committee_writes_a_field_serving_only_its_own_leagues(
    soccer_client, tournament, soccer_league, rescue_league
):
    field = _field(tournament, soccer_league)
    for url in _write_urls(tournament, field):
        # The delete page opens; the old edit URL redirects to the field's one page.
        assert soccer_client.get(url).status_code in (200, 302), url
    page = soccer_client.get(_url("field_detail_all", tournament, field))
    assert page.status_code == 200 and not page.context["read_only"]
    response = soccer_client.post(
        _url("field_detail_all", tournament, field), _form(soccer_league, name="Table 7")
    )
    assert response.status_code == 302
    field.refresh_from_db()
    assert field.name == "Table 7"
    assert soccer_client.post(_url("field_delete_all", tournament, field)).status_code == 302
    assert not Field.objects.filter(pk=field.pk).exists()


def test_each_committee_controls_its_own_sport_only(
    soccer_client, rescue_client, tournament, soccer_league, rescue_league
):
    field = _field(tournament, rescue_league, name="Line A", group="rescue")
    url = _league_url("field_detail", tournament, rescue_league, field)
    page = rescue_client.get(url)
    assert page.status_code == 200 and not page.context["read_only"]
    # The other sport's committee reads the same page, read-only, and may not save it.
    page = soccer_client.get(url)
    assert page.status_code == 200 and page.context["read_only"]
    response = soccer_client.post(url, {"name": "Line B", "scope": "listed"})
    assert response.status_code == 403


def test_a_committee_cannot_move_a_field_into_another_sports_league(
    soccer_client, tournament, soccer_league, rescue_league
):
    field = _field(tournament, soccer_league)
    url = _url("field_edit_all", tournament, field)
    response = soccer_client.post(url, _form(soccer_league, rescue_league))
    assert response.status_code == 400  # the form again, with an error
    assert "leagues" in response.context["form"].errors
    assert set(field.leagues.all()) == {soccer_league}


def test_a_committee_may_open_its_field_to_every_league_of_its_sport(
    soccer_client, tournament, soccer_league, rescue_league
):
    field = _field(tournament, soccer_league)
    response = soccer_client.post(
        _url("field_edit_all", tournament, field), {**_form(soccer_league), "scope": "any"}
    )
    assert response.status_code == 302
    assert not field.leagues.exists()
    assert set(Field.usable_by(soccer_league)) == {field}
    assert not Field.usable_by(rescue_league).exists()


def test_the_form_offers_only_the_leagues_the_caller_controls(
    soccer_client, tournament, soccer_league, rescue_league
):
    field = _field(tournament, soccer_league)
    for url in (_url("field_create_all", tournament), _url("field_detail_all", tournament, field)):
        queryset = soccer_client.get(url).context["form"].fields["leagues"].queryset
        assert list(queryset) == [soccer_league]


def test_create_cannot_add_a_foreign_league_but_can_add_its_own(
    soccer_client, tournament, soccer_league, rescue_league
):
    url = _url("field_create_all", tournament)
    response = soccer_client.post(url, _form(soccer_league, rescue_league, name="Table 9"))
    assert response.status_code == 400
    assert "leagues" in response.context["form"].errors
    assert not Field.objects.filter(name="Table 9").exists()
    response = soccer_client.post(url, _form(soccer_league, name="Table 9"))
    assert response.status_code == 302
    assert list(Field.objects.get(name="Table 9").leagues.all()) == [soccer_league]


def test_the_host_offers_soccer_leagues_only_on_the_tournament_fields_page(
    host_client, tournament, soccer_league, rescue_league
):
    second = LeagueFactory(tournament=tournament, abbrev="SLW", name="Soccer LW")
    field = _field(tournament, soccer_league)
    response = host_client.post(
        _url("field_edit_all", tournament, field), _form(second, name="Table 3")
    )
    assert response.status_code == 302
    assert set(Field.objects.get(pk=field.pk).leagues.all()) == {second}
    page = host_client.get(_url("field_create_all", tournament))
    assert set(page.context["form"].fields["leagues"].queryset) == {soccer_league, second}


def test_lists_show_every_field_of_the_page_but_actions_only_where_writable(
    rescue_client, tournament, soccer_league, rescue_league
):
    theirs = _field(tournament, soccer_league, name="Table 2")
    mine = _field(tournament, rescue_league, name="Line A", group="rescue")
    html = rescue_client.get(_url("field_list_all", tournament)).content.decode()
    # The tournament page lists soccer fields only.
    assert _url("field_detail_all", tournament, theirs) in html
    assert f"/fields/{mine.pk}/" not in html
    assert _url("field_edit_all", tournament, theirs) not in html
    assert _url("field_delete_all", tournament, theirs) not in html
    detail = rescue_client.get(_url("field_detail_all", tournament, theirs))
    assert detail.status_code == 200 and detail.context["read_only"]
    page = rescue_client.get(_league_url("field_list", tournament, rescue_league)).content.decode()
    assert "Line A" in page
    assert _league_url("field_edit", tournament, rescue_league, mine) in page


def test_league_page_refuses_a_field_of_another_sport(
    rescue_client, tournament, soccer_league, rescue_league
):
    field = _field(tournament)  # any soccer league
    window = FieldAvailabilityFactory(field=field)
    for name in ("field_edit", "field_delete"):
        url = _league_url(name, tournament, soccer_league, field)
        assert rescue_client.get(url).status_code == 403, name
        assert rescue_client.post(url, _form(soccer_league)).status_code == 403, name
    assert Field.objects.filter(pk=field.pk).exists()
    assert FieldAvailability.objects.filter(pk=window.pk).exists()
    page = rescue_client.get(_league_url("field_list", tournament, soccer_league)).content.decode()
    assert field.name in page
    assert _league_url("field_edit", tournament, soccer_league, field) not in page
    assert _league_url("field_delete", tournament, soccer_league, field) not in page


def test_league_page_committee_writes_its_own_field_and_the_form_limits_leagues(
    soccer_client, tournament, soccer_league, rescue_league
):
    field = _field(tournament, soccer_league)
    url = _league_url("field_detail", tournament, soccer_league, field)
    queryset = soccer_client.get(url).context["form"].fields["leagues"].queryset
    assert list(queryset) == [soccer_league]
    response = soccer_client.post(url, _form(soccer_league, rescue_league))
    assert response.status_code == 400
    assert "leagues" in response.context["form"].errors
    assert soccer_client.post(url, _form(soccer_league, name="Table 7")).status_code == 302
    field.refresh_from_db()
    assert field.name == "Table 7"
    page = soccer_client.get(_league_url("field_list", tournament, soccer_league)).content.decode()
    assert url in page


def test_league_page_create_cannot_add_a_foreign_league(
    soccer_client, tournament, soccer_league, rescue_league
):
    url = _league_url("field_create", tournament, soccer_league)
    queryset = soccer_client.get(url).context["form"].fields["leagues"].queryset
    assert list(queryset) == [soccer_league]
    response = soccer_client.post(url, _form(soccer_league, rescue_league, name="Table 9"))
    assert response.status_code == 400
    assert not Field.objects.filter(name="Table 9").exists()
    assert soccer_client.post(url, _form(soccer_league, name="Table 9")).status_code == 302


def test_league_page_host_renames_a_rescue_field_without_a_number(
    host_client, tournament, soccer_league, rescue_league
):
    field = _field(tournament, rescue_league, name="Line A", group="rescue")
    url = _league_url("field_edit", tournament, rescue_league, field)
    response = host_client.post(
        url,
        {"name": "Line B", "short_name": "LB", "scope": "listed", "leagues": [rescue_league.pk]},
    )
    assert response.status_code == 302
    field.refresh_from_db()
    assert (field.name, field.group) == ("Line B", "rescue")
