"""The example list, loaded: a made-up tournament small enough to add up by hand.

``example_list.json``: the level Junior with two leagues over five days.

- Line: 7 Entry teams of 2.5 people and 4 Open teams of 3, so 11 teams and 18 + 12 = 30 people.
  Its area Arena is built 4 times for Entry alone, and once more another way (Finals).
- Soccer: 10 teams of 4, its area Field built twice.
"""

import datetime
import json
from pathlib import Path

import pytest
from django.test import Client

from core.locreq import listfile, totals
from core.locreq.models import ReqDifference, ReqEditor

EXAMPLE = Path(__file__).with_name("example_list.json")


def example_data() -> dict:
    return json.loads(EXAMPLE.read_text())


class Venue:
    """The loaded list, with its nodes and lines by name."""

    def __init__(self, tournament):
        self.tournament = tournament
        self.tree = totals.load(tournament)

    def reload(self) -> totals.Tree:
        self.tree = totals.load(self.tournament)
        return self.tree

    def node(self, name: str):
        return next(n for n in self.tree.nodes.values() if n.name == name)

    def line(self, node: str, item: str, part: bool = False):
        owner = self.node(node)
        return next(
            line
            for line in self.tree.lines_of(owner)
            if line.item.name == item and bool(line.parent_id) == part
        )

    def differ(self, node: str, line, quantity=None, field_no: int = 0) -> ReqDifference:
        """``node`` gets its own number for ``line``; no number means not needed."""
        difference = ReqDifference.objects.create(
            line=line,
            node=self.node(node),
            field_no=field_no,
            quantity=quantity,
            not_needed=quantity is None,
        )
        self.reload()
        return difference

    def total(self, node: str, item: str, part: bool = False):
        return self.tree.total(self.line(node, item, part))


def _load(tournament) -> None:
    tournament.start_date = datetime.date(2027, 6, 17)
    tournament.end_date = datetime.date(2027, 6, 21)
    tournament.save(update_fields=["start_date", "end_date"])
    listfile.load_file(tournament, example_data(), None)


@pytest.fixture(scope="module")
def _loaded(_shared_rows, django_db_blocker) -> bool:
    """The example list, loaded once into the tournament the module shares (``tests/world.py``).
    Every test of a module that asks for ``venue`` then starts with the list, so a test that
    needs a tournament without one lives in a module that never asks."""
    if _shared_rows is None:
        return False
    with django_db_blocker.unblock():
        _load(_shared_rows["tournament"])
    return True


@pytest.fixture
def venue(_loaded, tournament):
    if not _loaded:
        _load(tournament)
    return Venue(tournament)


def _signed_in(user) -> Client:
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def organizer(host):
    """A client of ``host``, apart from the shared ``client``: an editor can post beside it."""
    return _signed_in(host)


@pytest.fixture
def line_editor(venue, user):
    """A client of ``user``, who edits the league Line and has no role in the tournament."""
    ReqEditor.objects.create(node=venue.node("Line"), user=user)
    return _signed_in(user)
