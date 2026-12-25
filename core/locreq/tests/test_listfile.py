"""Loading a list file: what arrives, and what a broken file is told."""

import json

import pytest

from core.locreq import listfile
from core.locreq.models import ReqItem, ReqTeamEstimate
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
    "a difference for an area that is not there": (
        lambda data: _arena(data)["lines"][0]["differences"][0].update(area="Podium"),
        "Arena, line 'Lamp'",
        "no competition area 'Podium' right below.",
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
        "it is in the file twice, or a number is out of range.",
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
