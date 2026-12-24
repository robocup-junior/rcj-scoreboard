"""Field types are editable rows (LF-01, TP-10, TP-11, DW7-L37)."""

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.fields import types as field_types
from core.league_catalog import CATALOG
from core.models import Field, FieldType, League
from core.setup.leagues import create_catalog_leagues
from core.tests.factories import FieldFactory, LeagueFactory, TournamentFactory
from rescue.models import RescueLeagueConfig
from tests.helpers import pick_rows

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def test_the_type_rows_and_their_rules(tournament):
    # A new tournament has the soccer and rescue types, and the seed is logged.
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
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
    # Types are per tournament.
    other = TournamentFactory()
    field_types.add_type(tournament, "Only here")
    assert "only-here" not in {t.code for t in field_types.types_of(other)}
    # Labels and choices follow the rows, with Other always there.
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
    # A name is added with a stable code, renamed, and unique.
    row = field_types.add_type(tournament, "Rescue line arena")
    assert row.code == "rescue-line-arena" and row.name == "Rescue line arena"
    assert field_types.rename_type(row, "Line arena") is True
    row.refresh_from_db()
    assert (row.code, row.name) == ("rescue-line-arena", "Line arena")  # the code is stable
    for bad in ("", "  ", "line arena", "Other"):
        with pytest.raises(field_types.FieldTypeError):
            field_types.add_type(tournament, bad)
    # A type in use is not deleted without a place to move them.
    row = field_types.add_type(tournament, "Arena")
    in_use = FieldFactory(tournament=tournament, table_type=row.code)
    league = LeagueFactory(tournament=tournament, table_type=row.code)
    assert field_types.use_of(row).sentence() == "1 field and 1 league"
    with pytest.raises(field_types.FieldTypeError, match="use this type"):
        field_types.delete_type(row)
    assert FieldType.objects.filter(pk=row.pk).exists()
    assert field_types.delete_type(row, move_to="2v2") == 2
    assert not FieldType.objects.filter(pk=row.pk).exists()
    in_use.refresh_from_db()
    league.refresh_from_db()
    assert in_use.table_type == "2v2" and league.table_type == "2v2"
    # Deleting to Other clears a league's type.
    row = field_types.add_type(tournament, "Pitch")
    league = LeagueFactory(tournament=tournament, table_type=row.code)
    field_types.delete_type(row, move_to="other")
    league.refresh_from_db()
    assert league.table_type == ""
    # Rooms have no type.
    room = Field.objects.create(
        tournament=tournament, name="Hall", short_name="Hall", group=Field.Group.ROOM
    )
    assert room.table_type == ""
    # A rescue type moves only to another rescue type.
    line = FieldType.objects.get(tournament=tournament, code="line")
    FieldFactory(tournament=tournament, group=Field.Group.RESCUE, table_type="line")
    assert field_types.move_targets(line) == [("maze", "Maze")]
    with pytest.raises(field_types.FieldTypeError):
        field_types.delete_type(line, move_to="1v1")
    added = field_types.add_type(tournament, "Rescue arena", "rescue")
    assert added.group == "rescue"
    assert ("rescue-arena", "Rescue arena") not in field_types.choices(tournament)  # soccer
    # A rescue field falls back to the first rescue type (data from before #553).
    line.delete()
    field = FieldFactory(tournament=tournament, group=Field.Group.RESCUE, table_type="1v1")
    assert field.table_type == "maze"
    # A standard league brings back a deleted standard type.
    FieldType.objects.get(tournament=tournament, code="2v2").delete()
    entry = next(e for e in CATALOG if e.table_type == "2v2")
    create_catalog_leagues(tournament, [entry])
    assert tournament.field_types.filter(code="2v2").exists()


def test_the_types_page_adds_gates_edits_and_deletes_through_the_red_page(host_client, tournament):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    page = host_client.get(_url("field_types", tournament))
    assert page.status_code == 200 and b"Field types" in page.content
    assert ("rescue", "Rescue", False) in pick_rows(page.content.decode(), "new_group")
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
    # A built-in type is never deleted or renamed, an own one is renamed.
    for code in ("2v2", "maze"):
        built_in = tournament.field_types.get(code=code)
        refused = host_client.post(
            _url("field_type_delete", tournament, pk=built_in.pk), {"move_to": "other"}
        )
        assert refused.status_code == 400 and FieldType.objects.filter(pk=built_in.pk).exists()
        host_client.post(_url("field_types", tournament), {f"name_{built_in.pk}": "Renamed"})
        built_in.refresh_from_db()
        assert built_in.name != "Renamed", code
    own = field_types.add_type(tournament, "Arena")
    host_client.post(_url("field_types", tournament), {f"name_{own.pk}": "Big arena"})
    own.refresh_from_db()
    assert own.name == "Big arena"
    # A page somebody saved over since is refused and keeps what was typed.
    token = host_client.get(_url("field_types", tournament)).context["token"]
    field_types.rename_type(own, "Bigger arena")
    draft = {"token": token, f"name_{own.pk}": "Small arena"}
    refused = host_client.post(_url("field_types", tournament), draft)
    assert refused.status_code == 409 and refused.context["token"] == token
    assert "Small arena" in {r["t"].name for r in refused.context["rows"] if r["t"]}
    own.refresh_from_db()
    assert own.name == "Bigger arena"
    # A rescue type is added from the page; the panel offers the tournament's types; built-ins
    # come first by group, then the tournament's own.
    response = host_client.post(
        _url("field_types", tournament), {"new_name": "Super team arena", "new_group": "rescue"}
    )
    assert response.status_code == 302
    assert tournament.field_types.get(code="super-team-arena").group == "rescue"
    field_types.add_type(tournament, "Pitch")
    rows = host_client.get(_url("field_types", tournament)).context["rows"]
    names = [r["t"].name if r["t"] else "Other" for r in rows]
    assert names == [
        "Soccer 1v1",
        "Soccer 2v2",
        "Other",
        "Line",
        "Maze",
        "Bigger arena",
        "Pitch",
        "Super team arena",
    ]
    page = host_client.get(_url("locations", tournament))
    assert ("pitch", "Pitch") in page.context["panel_data"]["types"]["soccer"]


def _rescue_league(tournament, abbrev, subleague):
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


@pytest.mark.sweep
def test_leagues_create_fields_of_their_own_sports_types(host_client, league, tournament):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    for code in ("1v1", "other"):
        page, response = _add(host_client, league, code, prefix=f"S{code}")
        soccer = dict(page.context["add_data"]["types"]["soccer"])
        assert soccer["1v1"] == "Soccer 1v1" and "line" not in soccer
        assert response.status_code == 302
        assert Field.objects.get(name=f"S{code} 1").table_type == code
    rescue_league = _rescue_league(tournament, "RM", "maze_entry")
    page, refused = _add(host_client, rescue_league, "1v1", prefix="Arena")
    rescue = dict(page.context["add_data"]["types"]["rescue"])
    assert "maze" in rescue and "1v1" not in rescue and "other" not in rescue
    assert refused.status_code == 400 and not Field.objects.filter(name="Arena 1").exists()
    _page, made = _add(host_client, rescue_league, "maze", prefix="Arena")
    assert made.status_code == 302
    field = Field.objects.get(name="Arena 1")
    assert (field.group, field.table_type) == ("rescue", "maze")
    # Saving a rescue field with a soccer type names the rescue types when refusing.
    field = FieldFactory(tournament=tournament, name="Arena C", group=Field.Group.RESCUE)
    refused = host_client.post(
        _url("locations", tournament),
        {
            "action": "save",
            "pk": field.pk,
            "name": "Arena C",
            "table_type": "2v2",
            "leagues": [rescue_league.pk],
        },
    )
    assert refused.status_code == 400
    error = refused.context["panel_data"]["panel"]["error"]
    assert "Choose one of the rescue field types: Line, Maze." in error
