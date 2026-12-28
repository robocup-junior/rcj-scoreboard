"""Loading a list file: what arrives, and what a broken file is told. Every test here starts
with a tournament that has no list."""

import json

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, transaction
from django.urls import reverse

from core.locreq import listfile
from core.locreq.models import (
    ReqDifference,
    ReqEditor,
    ReqItem,
    ReqItemType,
    ReqLine,
    ReqNode,
    ReqOrderStatus,
    ReqSnapshot,
    ReqTeamEstimate,
)
from core.locreq.tests.conftest import example_data

pytestmark = pytest.mark.django_db


def _line_league(data):
    return data["root"]["children"][0]["children"][0]


def _arena(data):
    return _line_league(data)["children"][0]


def test_loading_says_how_much_arrived(tournament):
    counts = listfile.load_file(tournament, example_data(), None)

    assert counts == {"nodes": 7, "lines": 12, "items": 6}


def test_a_file_with_only_the_expected_teams_fills_the_range(tournament):
    listfile.load_file(tournament, example_data(), None)

    entry = ReqTeamEstimate.objects.get(label="Entry")
    assert (entry.teams_min, entry.teams_expected, entry.teams_max) == (7, 7, 7)


def test_an_item_the_file_does_not_list_is_the_leagues_own(tournament):
    listfile.load_file(tournament, example_data(), None)

    bottle = ReqItem.objects.select_related("type").get(name="Water bottle")
    assert (bottle.type.name, bottle.league_specific) == (listfile.OTHER_TYPE, True)


def test_a_file_finds_its_names_in_any_case(tournament):
    data = example_data()
    data["root"]["lines"][0]["item"] = "table"
    _arena(data)["divisions"] = ["entry"]
    _arena(data)["lines"][0]["differences"][0]["area"] = "finals"

    listfile.load_file(tournament, data, None)

    assert not ReqItem.objects.filter(tournament=tournament, name="table").exists()
    arena = ReqNode.objects.get(name="Arena")
    assert [division.label for division in arena.divisions.all()] == ["Entry"]
    assert ReqDifference.objects.filter(node__name="Finals").exists()


def test_names_lose_the_spaces_around_them_as_on_the_forms(tournament):
    data = example_data()
    data["root"]["children"][0]["children"][1]["name"] = "  Soccer "
    data["root"]["lines"][0]["item"] = "Table "

    listfile.load_file(tournament, data, None)

    assert ReqNode.objects.filter(tournament=tournament, name="Soccer").exists()
    assert ReqItem.objects.filter(tournament=tournament, name__startswith="Table").count() == 1


def test_a_league_with_nothing_of_its_own_keeps_a_copy_of_what_it_gets(tournament):
    data = example_data()
    del data["root"]["children"][0]["children"][1]["children"]  # Soccer: teams alone

    listfile.load_file(tournament, data, None)

    assert ReqSnapshot.objects.filter(node__name="Soccer").exists()
    assert not ReqSnapshot.objects.filter(node__name="Junior").exists()


@pytest.mark.parametrize(
    "raw, message",
    [
        (b" " * (listfile.MAX_BYTES + 1), "The file is larger than 2 MB."),
        (b"\xff\xfe not text", "The file is not a JSON list file."),
        (b"{not json", "The file is not a JSON list file."),
        (b"[1, 2]", 'The file has no "root" level.'),
        (b'{"root": "Example Cup"}', 'The file has no "root" level.'),
    ],
)
def test_a_file_that_is_no_list_file_is_refused(raw, message):
    with pytest.raises(listfile.ListFileError, match=message):
        listfile.parse(raw)


def test_a_file_saved_with_a_byte_order_mark_is_read():
    raw = b"\xef\xbb\xbf" + json.dumps(example_data()).encode()

    assert listfile.parse(raw)["root"]["name"] == "Example Cup"


def _two_leagues_of_one_name(data):
    data["root"]["children"][0]["children"].append({"kind": "league", "name": "Line"})


BROKEN = {
    "a name with a character the database refuses": (
        lambda data: _arena(data).update(name="Are\x00na"),
        "Line",
        "a text holds a character a list cannot store.",
    ),
    "a number without end": (
        lambda data: _arena(data).update(count=float("inf")),
        "Arena",
        "a number is too large.",
    ),
    "more areas than any venue holds": (
        lambda data: _arena(data).update(count=1000),
        "Arena",
        "Ensure this value is less than or equal to 999.",
    ),
    "teams on a competition area": (
        lambda data: _arena(data).update(teams=[{"label": "Entry", "teams_expected": 4}]),
        "Line",
        "only a league has teams.",
    ),
    "a difference for an area that is not there": (
        lambda data: _arena(data)["lines"][0]["differences"][0].update(area="Podium"),
        "Arena, line 'Lamp'",
        "no competition area 'Podium' right below.",
    ),
    "a difference for an area named by a yes": (
        lambda data: (
            _arena(data)["children"][0].update(name="True"),
            _arena(data)["lines"][0]["differences"][0].update(area=True),
        ),
        "Arena, line 'Lamp'",
        "no competition area True right below.",
    ),
    "a difference for no area in particular": (
        lambda data: _arena(data)["lines"][0]["differences"][1].pop("field_no"),
        "Arena, line 'Lamp'",
        "Arena cannot have a number of its own for this line.",
    ),
    "a difference with a number that is also not needed": (
        lambda data: _arena(data)["lines"][0]["differences"][1].update(quantity="1"),
        "Arena, line 'Lamp'",
        "Give a number or say it is not needed, not both.",
    ),
    "a difference for an area past the last": (
        lambda data: _arena(data)["lines"][0]["differences"][2].update(field_no=5),
        "Arena, line 'Lamp'",
        "area 5 of Arena cannot have a number of its own for this line.",
    ),
    "an area for a division the league does not have": (
        lambda data: _arena(data).update(divisions=["Masters"]),
        "Arena",
        "the league has no teams row 'Masters'.",
    ),
    "a line without an item": (
        lambda data: data["root"]["lines"][0].update(item=""),
        "Example Cup",
        "a line needs an item.",
    ),
    "a part with parts": (
        lambda data: data["root"]["lines"][0]["parts"][0].update(parts=[{"item": "Chair"}]),
        "Example Cup",
        "a part cannot have parts of its own.",
    ),
    "a number in words": (
        lambda data: _line_league(data)["lines"][0].update(quantity="many"),
        "Line",
        "'many' is not a number.",
    ),
    "a name twice below one node": (
        _two_leagues_of_one_name,
        "Line",
        "the name is in the file twice.",
    ),
    "an item under two spellings": (
        lambda data: data["types"][0]["items"].append("chair"),
        "Item 'chair'",
        "the name is in the file twice.",
    ),
    "a divisor that is not whole": (
        lambda data: data["root"]["lines"][1].update(per_n=1.5),
        "Example Cup",
        "1.5 is not a whole number.",
    ),
    "yes or no in words": (
        lambda data: _arena(data)["lines"][0]["differences"][1].update(not_needed="false"),
        "Arena, line 'Lamp'",
        "'false' is not true or false.",
    ),
    "a league below a league": (
        lambda data: _arena(data).update(kind="league"),
        "Arena",
        "",
    ),
    "a list where one thing belongs": (
        lambda data: data["root"].update(children="Junior"),
        "",
        "The file is not built like a list file.",
    ),
}


@pytest.mark.parametrize("case", BROKEN)
def test_a_broken_file_says_where_and_loads_nothing(tournament, case):
    break_it, where, why = BROKEN[case]
    data = example_data()
    break_it(data)

    with pytest.raises(listfile.ListFileError) as refused:
        listfile.load_file(tournament, data, None)

    message = str(refused.value)
    assert where in message
    assert message.endswith(why)
    assert not listfile.has_list(tournament)
    assert not ReqItem.objects.filter(tournament=tournament).exists()


# --- the set-up page of a tournament without a list ------------------------------------------


def _setup(client, tournament, **data):
    return client.post(reverse("tournament:locreq_setup", kwargs={"slug": tournament.slug}), data)


@pytest.mark.parametrize(
    "data, message",
    [
        ({"action": "load"}, "Choose a list file."),
        ({"action": "load", "list_file": b"{}"}, "The file has no &quot;root&quot; level."),
        ({"action": "editor_add", "email": "new@example.test"}, "Pick the level or league"),
        ({"action": "merge"}, "Unknown action."),
    ],
)
def test_a_set_up_post_that_is_refused(tournament, host_client, data, message):
    if "list_file" in data:
        data = {**data, "list_file": SimpleUploadedFile("list.json", data["list_file"])}

    response = _setup(host_client, tournament, **data)

    assert response.status_code == 400
    assert message in response.content.decode()
    assert not listfile.has_list(tournament)


def test_starting_an_empty_list_makes_the_top_level(tournament, host_client):
    _setup(host_client, tournament, action="start")

    top = ReqNode.objects.get(tournament=tournament)
    assert (top.kind, top.parent, top.name) == ("level", None, tournament.name)


@pytest.mark.parametrize("holds", ["items", "a copy of last year"])
def test_an_entry_without_lines_can_still_hold_what_its_name_is_typed_for(
    tournament, host_client, holds
):
    if holds == "items":
        _setup(host_client, tournament, action="start")
        ReqItemType.objects.create(tournament=tournament, name="Power")
        node = ReqNode.objects.get(tournament=tournament)
    else:
        data = example_data()
        soccer = data["root"]["children"][0]["children"][1]
        del soccer["children"], soccer["teams"]
        listfile.load_file(tournament, data, None)
        node = ReqNode.objects.get(name="Soccer")
    url = reverse("tournament:locreq_node_delete", kwargs={"slug": tournament.slug, "pk": node.pk})

    host_client.post(url, {"confirm_name": ""})

    assert ReqNode.objects.filter(pk=node.pk).exists()


def test_a_part_keeps_its_differences(tournament):
    data = example_data()
    table = _line_league(data)["lines"][0]
    table["reach"], table["basis"] = "areas", "fixed"
    del table["place"]
    table["parts"][0]["differences"] = [{"area": "Arena", "quantity": "5"}]

    listfile.load_file(tournament, data, None)

    assert ReqDifference.objects.get(line__parent__isnull=False).quantity == 5


def test_an_item_type_waits_for_a_list(tournament, host_client):
    url = reverse("tournament:locreq_type_add", kwargs={"slug": tournament.slug})

    assert host_client.post(url, {"name": "Power"}).status_code == 404


def test_the_database_deletes_a_list_with_its_tournament_for_the_previous_release(tournament, user):
    listfile.load_file(tournament, example_data(), None)
    league = ReqNode.objects.get(name="Line")
    ReqEditor.objects.create(node=league, user=user)
    ReqOrderStatus.objects.create(item=ReqItem.objects.first(), unit="pcs", node=league)
    assert ReqDifference.objects.exists() and ReqSnapshot.objects.exists()
    rows = [ReqNode, ReqTeamEstimate, ReqItem, ReqLine, ReqDifference, ReqEditor, ReqOrderStatus]

    # Undone again: the tables the previous release knows still point at the tournament.
    with transaction.atomic():
        with connection.cursor() as cursor:  # no Django collector, as that release deletes
            cursor.execute("DELETE FROM core_tournament WHERE id = %s", [tournament.pk])
        left = [model.__name__ for model in [*rows, ReqSnapshot] if model.objects.exists()]
        tagged = ReqNode.divisions.through.objects.exists()
        transaction.set_rollback(True)

    assert (left, tagged) == ([], False)
