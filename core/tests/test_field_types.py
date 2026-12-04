"""Field types are editable rows (LF-01, TP-10, TP-11, DW7-L37)."""

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.fields import types as field_types
from core.models import Field, FieldType, League
from core.tests.factories import FieldFactory, LeagueFactory, TournamentFactory
from tests.helpers import pick_rows

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def test_a_new_tournament_has_the_soccer_and_rescue_types_and_the_seed_is_logged(tournament):
    assert list(tournament.field_types.values_list("code", "name", "group")) == [
        ("1v1", "Soccer 1v1", "soccer"),
        ("2v2", "Soccer 2v2", "soccer"),
        ("line", "Line", "rescue"),
        ("maze", "Maze", "rescue"),
    ]
    entries = LogEntry.objects.filter(
        content_type__model="fieldtype", additional_data__tournament_id=tournament.pk
    )
    assert entries.count() == 4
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


@pytest.mark.parametrize("code", ["1v1", "2v2", "line", "maze"])
def test_a_built_in_type_is_never_deleted_or_renamed(host_client, tournament, code):
    row = tournament.field_types.get(code=code)
    delete = _url("field_type_delete", tournament, pk=row.pk)
    refused = host_client.post(delete, {"move_to": "other"})
    assert refused.status_code == 400 and FieldType.objects.filter(pk=row.pk).exists()
    host_client.post(_url("field_types", tournament), {f"name_{row.pk}": "Renamed"})
    row.refresh_from_db()
    assert row.name != "Renamed"
    own = field_types.add_type(tournament, "Arena")
    host_client.post(_url("field_types", tournament), {f"name_{own.pk}": "Big arena"})
    own.refresh_from_db()
    assert own.name == "Big arena"


def test_the_panel_offers_the_tournament_types(host_client, tournament):
    field_types.add_type(tournament, "Rescue line arena")
    page = host_client.get(_url("locations", tournament))
    assert ("rescue-line-arena", "Rescue line arena") in page.context["panel_data"]["types"][
        "soccer"
    ]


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


def _rescue_league(tournament, abbrev, subleague):
    from rescue.models import RescueLeagueConfig

    league = LeagueFactory(tournament=tournament, abbrev=abbrev, league_type=League.Type.RESCUE)
    RescueLeagueConfig.objects.update_or_create(league=league, defaults={"subleague": subleague})
    return league


def _add(client, league, code, prefix="Field"):
    """The Add fields page and one new field of ``code``."""
    url = _url("locations_add", league.tournament)
    data = {
        "group": Field.group_for(league),
        "table_type": code,
        "prefix": prefix,
        "count": "1",
        "leagues": [league.pk],
    }
    return client.get(url), client.post(url, data)


@pytest.mark.parametrize("code", ["1v1", "2v2", "other"])
def test_a_soccer_league_creates_fields_of_each_soccer_type(host_client, league, code):
    page, response = _add(host_client, league, code)
    soccer = dict(page.context["add_data"]["types"]["soccer"])
    assert soccer["1v1"] == "Soccer 1v1" and "line" not in soccer
    assert response.status_code == 302
    assert Field.objects.get(name="Field 1").table_type == code


@pytest.mark.parametrize("code", ["line", "maze"])
def test_a_rescue_league_creates_fields_of_each_rescue_type(host_client, tournament, code):
    league = _rescue_league(tournament, "RL", "line")
    page, response = _add(host_client, league, code, prefix="Arena")
    rescue = dict(page.context["add_data"]["types"]["rescue"])
    assert "maze" in rescue and "1v1" not in rescue and "other" not in rescue
    assert response.status_code == 302
    field = Field.objects.get(name="Arena 1")
    assert (field.group, field.table_type) == ("rescue", code)


def test_a_rescue_field_refuses_soccer_types(host_client, tournament):
    league = _rescue_league(tournament, "RM", "maze_entry")
    _page, refused = _add(host_client, league, "1v1", prefix="Arena")
    assert refused.status_code == 400 and not Field.objects.filter(name="Arena 1").exists()
    _page, made = _add(host_client, league, "maze", prefix="Arena")
    assert made.status_code == 302 and Field.objects.get(name="Arena 1").table_type == "maze"


def test_rooms_have_no_type(tournament):
    room = Field.objects.create(
        tournament=tournament, name="Hall", short_name="Hall", group=Field.Group.ROOM
    )
    assert room.table_type == ""


def test_a_rescue_type_moves_only_to_another_rescue_type(tournament):
    line = FieldType.objects.get(tournament=tournament, code="line")
    FieldFactory(tournament=tournament, group=Field.Group.RESCUE, table_type="line")
    assert field_types.move_targets(line) == [("maze", "Maze")]
    with pytest.raises(field_types.FieldTypeError):
        field_types.delete_type(line, move_to="1v1")
    added = field_types.add_type(tournament, "Arena", "rescue")
    assert added.group == "rescue"
    assert ("arena", "Arena") not in field_types.choices(tournament)  # soccer choices


def test_the_types_page_adds_a_rescue_type(host_client, tournament):
    page = host_client.get(_url("field_types", tournament)).content.decode()
    assert ("rescue", "Rescue", False) in pick_rows(page, "new_group")
    response = host_client.post(
        _url("field_types", tournament), {"new_name": "Super team arena", "new_group": "rescue"}
    )
    assert response.status_code == 302
    assert tournament.field_types.get(code="super-team-arena").group == "rescue"


def test_a_rescue_field_falls_back_to_the_first_rescue_type(tournament):
    FieldType.objects.get(tournament=tournament, code="line").delete()  # data from before #553
    field = FieldFactory(tournament=tournament, group=Field.Group.RESCUE, table_type="1v1")
    assert field.table_type == "maze"


def test_a_rescue_field_save_names_the_rescue_types_when_refusing(host_client, tournament):
    league = _rescue_league(tournament, "RX", "line")
    field = FieldFactory(tournament=tournament, name="Arena C", group=Field.Group.RESCUE)
    refused = host_client.post(
        _url("locations", tournament),
        {
            "action": "save",
            "pk": field.pk,
            "name": "Arena C",
            "table_type": "2v2",
            "leagues": [league.pk],
        },
    )
    assert refused.status_code == 400
    error = refused.context["panel_data"]["panel"]["error"]
    assert "Choose one of the rescue field types: Line, Maze." in error


def test_built_ins_come_first_by_group_then_the_tournaments_own(host_client, tournament):
    field_types.add_type(tournament, "Arena", "rescue")
    field_types.add_type(tournament, "Pitch")
    rows = host_client.get(_url("field_types", tournament)).context["rows"]
    names = [r["t"].name if r["t"] else "Other" for r in rows]
    assert names == ["Soccer 1v1", "Soccer 2v2", "Other", "Line", "Maze", "Pitch", "Arena"]
