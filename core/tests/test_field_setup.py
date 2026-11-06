"""The Fields step: names editor (rename) and the "Add fields" form (P-S4, FIELDS-2 a)."""

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core import setup_templates, wizard
from core.models import Field
from core.setup_apply import apply_template
from core.tests.factories import FieldFactory, LeagueFactory
from tests.helpers import assert_access

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


@pytest.fixture
def started(tournament):
    apply_template(tournament, setup_templates.load("rcj-standard"))
    wizard.enable(tournament, steps={"basics": wizard.DONE})
    return tournament


def _add(client, tournament, **extra):
    data = {"add": "fields", "prefix": "Table", "count": "2", "table_type": "other", **extra}
    return client.post(_url("field_names_all", tournament), data)


def test_add_really_creates_the_fields_and_the_list_shows_them(host_client, started):
    response = _add(host_client, started)
    assert response.status_code == 302 and response["Location"].endswith("#fields-list")
    assert sorted(Field.objects.values_list("name", flat=True)) == ["Table 1", "Table 2"]
    page = host_client.get(response["Location"].split("#")[0]).content.decode()
    assert "Added 2 fields (Table 1, Table 2)." in page
    assert page.count("<tr>") >= 3  # the list has a row per field


def test_name_start_is_honoured_and_numbering_continues(host_client, started):
    FieldFactory(tournament=started, name="Table 9", short_name="T9")
    _add(host_client, started, prefix="Court", count="2")
    _add(host_client, started, prefix="Table", count="1")
    _add(host_client, started, prefix="Court", count="1")
    names = sorted(Field.objects.values_list("name", flat=True))
    assert names == ["Court 1", "Court 2", "Court 3", "Table 10", "Table 9"]


def test_type_and_leagues_are_stored_and_no_league_means_any(host_client, started):
    sir = LeagueFactory(tournament=started, abbrev="SIR", table_type="2v2")
    sv = LeagueFactory(tournament=started, abbrev="SV", table_type="1v1")
    _add(host_client, started, count="1", table_type="2v2", leagues=[str(sir.pk), str(sv.pk)])
    _add(host_client, started, count="1", table_type="other")
    first, second = Field.objects.order_by("pk")
    assert first.table_type == "2v2" and set(first.leagues.all()) == {sir, sv}
    assert second.table_type == "other" and not second.leagues.exists()


def test_every_created_field_is_in_the_audit_log(host_client, started):
    before = LogEntry.objects.filter(content_type__model="field").count()
    _add(host_client, started, count="3")
    assert LogEntry.objects.filter(content_type__model="field").count() - before == 3


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ({"count": "0"}, "How many"),
        ({"count": "x"}, "How many"),
        ({"count": "61"}, "How many"),
        ({"table_type": "bogus"}, "Choose a table type"),
        ({"prefix": "Pitch", "count": "1", "table_type": "other"}, None),
    ],
)
def test_a_bad_form_creates_nothing_and_keeps_what_was_typed(host_client, started, extra, message):
    response = _add(host_client, started, **extra)
    if message is None:  # a prefix without digits is fine: the number is added
        assert response.status_code == 302 and Field.objects.get().name == "Pitch 1"
        return
    html = response.content.decode()
    assert response.status_code == 200 and message in html
    assert not Field.objects.exists()
    assert 'name="count"' in html


def test_a_league_of_another_tournament_is_refused(host_client, started):
    foreign = LeagueFactory(abbrev="XX")
    response = _add(host_client, started, leagues=[str(foreign.pk)])
    assert response.status_code == 200 and "only leagues you manage" in response.content.decode()
    assert not Field.objects.exists()


def test_a_committee_must_pick_a_league_it_manages(client_for, started):
    soccer = LeagueFactory(tournament=started, abbrev="SO", league_type="soccer")
    rescue = LeagueFactory(tournament=started, abbrev="RS", league_type="rescue")
    client = client_for("soccer.committee")
    page = _add(client, started)
    assert page.status_code == 200 and "Pick a league you manage" in page.content.decode()
    refused = _add(client, started, leagues=[str(rescue.pk)])
    assert refused.status_code == 200 and not Field.objects.exists()
    assert _add(client, started, leagues=[str(soccer.pk)]).status_code == 302
    assert Field.objects.count() == 2


def test_the_form_is_below_the_list_and_the_calendar_embed_is_in_hours_mode(host_client, started):
    FieldFactory(tournament=started, name="Table 1", short_name="T1")
    html = host_client.get(_url("field_list_all", started)).content.decode()
    assert html.index("<table") < html.index("data-add-fields") < html.index('id="cal-app"')
    assert 'data-slice-paint="1"' in html and 'data-slice-toggle="1"' in html
    assert 'data-slice-lane="0"' in html
    assert "Reset leagues to the type" in html
    # Gone: the draft rows, the "Add several at once" form, the per-row windows and the fill button.
    for old in ("data-draft", "Add several at once", "Windows", "Fill Hours", "Set playing times"):
        assert old not in html, old


def test_no_calendar_embed_and_no_form_for_someone_who_cannot_change_fields(client_for, started):
    html = client_for("scorer").get(_url("field_list_all", started)).content.decode()
    assert "data-add-fields" not in html and 'id="cal-app"' not in html


def test_the_suggestion_comes_from_the_leagues_table_type_data_not_from_code(host_client, started):
    LeagueFactory(tournament=started, abbrev="SIR", table_type="2v2")
    LeagueFactory(tournament=started, abbrev="IR", table_type="")
    html = host_client.get(_url("field_list_all", started)).content.decode()
    assert 'data-type="2v2"' in html and 'data-type=""' in html


def test_add_access(client_for, tournament):
    url = _url("field_names_all", tournament)
    assert_access(
        client_for,
        url,
        method="post",
        data={"add": "fields", "prefix": "T", "count": "1", "table_type": "other"},
        anon=404,
        viewer=403,
        scorer=403,
        host=302,
    )
