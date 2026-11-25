"""Field types are editable rows (LF-01, TP-10, TP-11, DW7-L37)."""

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.fields import types as field_types
from core.models import Field, FieldType, League
from core.tests.factories import FieldFactory, LeagueFactory, TournamentFactory

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def test_a_new_tournament_has_the_types_1v1_and_2v2_and_the_seed_is_logged(tournament):
    assert list(tournament.field_types.values_list("code", "name")) == [
        ("1v1", "1v1"),
        ("2v2", "2v2"),
    ]
    entries = LogEntry.objects.filter(
        content_type__model="fieldtype", additional_data__tournament_id=tournament.pk
    )
    assert entries.count() == 2
    assert all(e.additional_data.get("source") == "system" for e in entries)


def test_labels_and_choices_follow_the_rows_with_other_always_there(tournament):
    two = FieldType.objects.get(tournament=tournament, code="2v2")
    two.name = "Two against two"
    two.save()
    assert field_types.label_map(tournament)["2v2"] == "Two against two"
    assert field_types.choices(tournament)[-1] == ("other", "Other")
    field = FieldFactory(tournament=tournament, table_type="2v2")
    assert field.get_table_type_display() == "Two against two"
    assert (
        FieldFactory(tournament=tournament, table_type="other").get_table_type_display() == "Other"
    )


def test_add_rename_and_unique_names(tournament):
    row = field_types.add_type(tournament, "Rescue line arena")
    assert row.code == "rescue-line-arena" and row.name == "Rescue line arena"
    assert field_types.rename_type(row, "Line arena") is True
    row.refresh_from_db()
    assert (row.code, row.name) == ("rescue-line-arena", "Line arena")  # the code is stable
    for bad in ("", "  ", "line arena", "Other"):
        with pytest.raises(field_types.FieldTypeError):
            field_types.add_type(tournament, bad)


def test_a_type_in_use_is_not_deleted_without_a_place_to_move_them(tournament):
    row = field_types.add_type(tournament, "Arena")
    FieldFactory(tournament=tournament, table_type=row.code)
    LeagueFactory(tournament=tournament, table_type=row.code)
    assert field_types.use_of(row).sentence() == "1 field and 1 league"
    with pytest.raises(field_types.FieldTypeError, match="use this type"):
        field_types.delete_type(row)
    assert FieldType.objects.filter(pk=row.pk).exists()
    assert field_types.delete_type(row, move_to="2v2") == 2
    assert not FieldType.objects.filter(pk=row.pk).exists()
    assert Field.objects.get(tournament=tournament).table_type == "2v2"
    assert League.objects.get(tournament=tournament).table_type == "2v2"


def test_deleting_to_other_clears_a_leagues_type(tournament):
    row = field_types.add_type(tournament, "Arena")
    league = LeagueFactory(tournament=tournament, table_type=row.code)
    field_types.delete_type(row, move_to="other")
    league.refresh_from_db()
    assert league.table_type == ""


def test_the_views_gate_edit_and_delete_through_the_red_page(host_client, tournament):
    page = host_client.get(_url("field_types", tournament))
    assert page.status_code == 200 and b"Field types" in page.content
    response = host_client.post(_url("field_types", tournament), {"new_name": "Rescue line arena"})
    assert response.status_code == 302
    row = tournament.field_types.get(code="rescue-line-arena")
    FieldFactory(tournament=tournament, table_type=row.code)
    delete = _url("field_type_delete", tournament, pk=row.pk)
    html = host_client.get(delete).content.decode()
    assert "1 field</strong> use this type" in html and 'name="move_to"' in html
    refused = host_client.post(delete, {})
    assert refused.status_code == 400 and FieldType.objects.filter(pk=row.pk).exists()
    assert host_client.post(delete, {"move_to": "1v1"}).status_code == 302
    assert not FieldType.objects.filter(pk=row.pk).exists()


def test_a_field_form_offers_the_tournament_types(host_client, tournament):
    field_types.add_type(tournament, "Rescue line arena")
    html = host_client.get(_url("field_create_all", tournament)).content.decode()
    assert 'value="rescue-line-arena"' in html and "Rescue line arena" in html


def test_a_standard_league_brings_back_a_deleted_standard_type(tournament):
    from core.league_catalog import CATALOG
    from core.setup.leagues import create_catalog_leagues

    FieldType.objects.get(tournament=tournament, code="2v2").delete()
    entry = next(e for e in CATALOG if e.table_type == "2v2")
    create_catalog_leagues(tournament, [entry])
    assert tournament.field_types.filter(code="2v2").exists()


def test_types_are_per_tournament():
    a, b = TournamentFactory(), TournamentFactory()
    field_types.add_type(a, "Only in A")
    assert "only-in-a" not in {t.code for t in field_types.types_of(b)}
