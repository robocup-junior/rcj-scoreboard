"""How the lines of the example list add up (the numbers: see ``conftest.py``)."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from core.locreq import due, moves, order, page, snapshots
from core.locreq.models import (
    ReqEditor,
    ReqLine,
    ReqNode,
    ReqOrderStatus,
    ReqSnapshot,
    ReqTeamEstimate,
)
from core.locreq.text import amount, counting, plain
from core.tests.factories import UserFactory

pytestmark = pytest.mark.django_db

ROOT = "Example Cup"


@pytest.mark.parametrize(
    "node, fields, teams, members",
    [
        (ROOT, 6, 21, 70),  # Finals is Arena used another way: not six plus one
        ("Line", 4, 11, 30),  # 7 x 2.5 = 17.5 people are 18, per division
        ("Arena", 4, 7, 18),  # built for Entry alone
        ("Finals", 1, 11, 30),  # no divisions named: the whole league
        ("Soccer", 2, 10, 40),
    ],
)
def test_what_a_line_is_counted_by(venue, node, fields, teams, members):
    tree, node = venue.tree, venue.node(node)
    assert (tree.fields(node), tree.teams(node), tree.members(node)) == (fields, teams, members)


@pytest.mark.parametrize(
    "node, item, part, total",
    [
        (ROOT, "Table", False, 3),  # once, here
        (ROOT, "Chair", True, 6),  # 2 per table
        (ROOT, "Socket", False, 11),  # 1 per 2 teams, rounded up in each league: 6 + 5
        (ROOT, "Extension lead", True, 11),  # 1 per socket, in each league
        (ROOT, "Chair", False, 12),  # 2 per area: Arena 8, Field 4, nothing for Finals
        ("Line", "Table", False, 13),  # 11 teams and 2 spare
        ("Line", "Chair", True, 39),  # 3 per table, the spare tables too
        ("Line", "Water bottle", False, 8),  # 30 people, 1 per 4, rounded up
        ("Line", "Socket", False, 10),  # 2 per day, 17 to 21 June
        ("Arena", "Lamp", False, 10),  # 2 x two areas, none for no. 2, 5 for no. 3, 1 for Finals
        ("Arena", "Socket", False, 7),  # per team of the area's divisions
        ("Finals", "Chair", False, 4),  # its own line counts there alone
    ],
)
def test_a_line_adds_up_over_everything_it_reaches(venue, node, item, part, total):
    assert venue.total(node, item, part) == total


@pytest.mark.parametrize(
    "where, item, quantity, field_no, total",
    [
        ("Soccer", "Socket", 2, 0, 16),  # a league: 6 + 2 per 2 of 10 teams
        ("Junior", "Socket", None, 0, 0),  # a level, for every league below it
        ("Line", "Chair", 3, 0, 16),  # a league, for its areas: Arena 12, Field stays 4
        ("Arena", "Chair", None, 0, 4),  # an area: not needed there
        ("Field", "Chair", 5, 1, 15),  # one single area: 8 + 2 + 5
        ("Field", "Chair", None, 2, 10),  # one single area needs none: 8 + 2
        ("Finals", "Chair", 3, 0, 15),  # the area used another way adds its own number: 12 + 3
    ],
)
def test_a_difference_replaces_the_number_where_it_is_set(
    venue, where, item, quantity, field_no, total
):
    line = venue.line(ROOT, item)

    venue.differ(where, line, quantity, field_no)

    assert venue.tree.total(line) == total


@pytest.mark.parametrize("taken_out", [[0, 1], [1, 2]])  # the area and one; each of the two
def test_a_line_nothing_needs_adds_no_spare(venue, taken_out):
    chair = venue.line(ROOT, "Chair")
    chair.spare = 2
    chair.save()

    for field_no in taken_out:
        venue.differ("Field", chair, None, field_no=field_no)

    assert venue.tree.total_at(chair, venue.node("Field")) == 0


def test_an_area_used_another_way_gets_no_parts_or_numbers_from_above(venue):
    chair = venue.line(ROOT, "Chair")
    ReqLine.objects.create(
        node=chair.node, parent=chair, item=chair.item, reach=chair.reach, basis="parent"
    )
    venue.differ("Line", chair, 2)

    received = venue.reload().received(venue.node("Finals"))

    assert [r.line.parent_id for r in received] == [None, None, None]
    assert next(r for r in received if r.line == chair).set_by is None


def test_metres_are_not_rounded_up_to_whole_ones(venue):
    table = venue.line(ROOT, "Table")
    table.unit, table.quantity, table.per_n = ReqLine.Unit.METRES, Decimal("4.5"), 2
    table.save()

    assert venue.reload().total(table) == Decimal("2.25") + table.spare


def test_the_largest_numbers_the_fields_take_still_add_up(venue):
    entry = ReqTeamEstimate.objects.get(label="Entry")
    entry.teams_expected, entry.members_per_team = 2_000_000_000, Decimal("999")
    entry.save()
    table, chair = venue.line("Line", "Table"), venue.line("Line", "Chair", part=True)
    table.basis, table.quantity = ReqLine.Basis.MEMBER, Decimal("99999999")
    table.save()
    chair.unit, chair.quantity = ReqLine.Unit.METRES, Decimal("99999999")
    chair.save()

    assert venue.reload().total(chair) > 10**28


def test_the_nearest_difference_wins(venue):
    socket = venue.line(ROOT, "Socket")
    venue.differ("Junior", socket, None)

    venue.differ("Line", socket, 1)

    tree = venue.tree
    assert tree.total_at(socket, venue.node("Line")) == 6
    assert tree.total_at(socket, venue.node("Soccer")) == 0


def test_a_part_of_a_line_that_is_not_needed_is_not_needed_either(venue):
    venue.differ("Soccer", venue.line(ROOT, "Socket"), None)

    assert venue.total(ROOT, "Extension lead", part=True) == 6


@pytest.mark.parametrize(
    "owner, item, node, field_no, can",
    [
        (ROOT, "Socket", "Soccer", 0, True),  # counted there
        (ROOT, "Socket", "Junior", 0, True),  # on the way down
        (ROOT, "Socket", ROOT, 0, False),  # its own node changes the line itself
        (ROOT, "Socket", "Arena", 0, False),  # counted per league, not at an area
        (ROOT, "Socket", "Soccer", 1, False),  # a league has no single areas
        (ROOT, "Chair", "Line", 0, True),
        (ROOT, "Chair", "Field", 2, True),
        (ROOT, "Chair", "Field", 3, False),  # there are two
        (ROOT, "Chair", "Finals", 0, True),  # an area below one the line is counted at
        ("Arena", "Lamp", "Arena", 0, False),
        ("Arena", "Lamp", "Arena", 4, True),  # a single area, at the line's own area too
        ("Arena", "Socket", "Arena", 1, False),  # counted per team: no single areas
        ("Line", "Table", "Arena", 0, False),  # needed at the league, here
    ],
)
def test_where_a_line_can_differ(venue, owner, item, node, field_no, can):
    line = venue.line(owner, item)

    assert venue.tree.can_differ(line, venue.node(node), field_no) is can


@pytest.mark.parametrize(
    "node, received, passing",
    [
        ("Junior", [], ["Socket", "Extension lead", "Chair"]),
        ("Line", ["Socket", "Extension lead"], ["Chair"]),
        ("Arena", ["Chair"], []),
        ("Finals", ["Chair", "Lamp", "Socket"], []),  # everything of the area it is a use of
    ],
)
def test_the_lines_a_node_gets_from_above(venue, node, received, passing):
    tree, node = venue.tree, venue.node(node)

    assert [r.line.item.name for r in tree.received(node)] == received
    assert [r.line.item.name for r in page.passing(tree, node)] == passing


def test_a_line_says_who_differs_from_it(venue):
    socket = venue.line(ROOT, "Socket")
    venue.differ("Soccer", socket, 2)

    spread = venue.tree.spread(socket)

    assert spread.differing == [(venue.node("Soccer"), 2)]
    assert (len(spread.reached), spread.not_needed) == (2, [])


# --- the order list ------------------------------------------------------------------------


def test_the_order_list_adds_up_what_the_organizers_provide(venue):
    rows = order.order_rows(venue.tree)

    # Line brings its water bottles itself; its lamps are its own, named after it.
    assert [(row.name, row.total) for row in rows] == [
        ("Chair", 61),
        ("Table", 16),
        ("Extension lead", 11),
        ("Socket", 28),
        ("LN lamp", 10),
    ]
    by_holder = {venue.tree.nodes[pk].name: share for pk, share in rows[0].shares.items()}
    assert by_holder == {ROOT: 6, "Line": 51, "Soccer": 4}


def test_another_size_of_an_item_is_a_row_of_its_own(venue):
    chair = venue.line(ROOT, "Chair").item
    for node, quantity, size in [("Soccer", 3, "with armrests"), (ROOT, 2, " With  Armrests ")]:
        ReqLine.objects.create(
            node=venue.node(node), item=chair, quantity=quantity, specification=size
        )

    rows = order.order_rows(venue.reload())[:2]

    assert [(row.name, row.specification, row.total) for row in rows] == [
        ("Chair", "", 61),
        ("Chair", "with armrests", 5),
    ]
    assert rows[0].key != rows[1].key


@pytest.mark.parametrize("ticked_for, more", [(50, 11), (61, None), (70, None), (None, None)])
def test_a_ticked_row_says_how_much_it_has_grown_since(venue, ticked_for, more):
    chair = venue.line(ROOT, "Chair").item
    ReqOrderStatus.objects.create(item=chair, unit="pcs", acquired_total=ticked_for)

    row = order.order_rows(venue.tree)[0]

    assert (row.total, row.acquired_more, row.set_up_more) == (61, more, None)


def test_a_tick_stays_with_its_row_of_the_order_list(venue):
    lamp = venue.line("Arena", "Lamp")
    status = ReqOrderStatus.objects.create(item=lamp.item, unit="pcs", node=venue.node("Line"))
    ReqOrderStatus.objects.create(item=lamp.item, unit="pcs", node=venue.node("Soccer"))

    rows = {row.name: row for row in order.order_rows(venue.tree)}

    assert rows["LN lamp"].status == status
    assert rows["Chair"].status is None


def test_a_league_specific_line_from_above_is_each_leagues_own_row(venue):
    root, lamp = venue.node(ROOT), venue.line("Arena", "Lamp").item
    ReqLine.objects.create(
        node=root, item=lamp, reach="leagues", place="team_area", league_specific=True
    )

    rows = {row.name: row.total for row in order.order_rows(venue.reload())}

    assert (rows["LN lamp"], rows["SO lamp"]) == (11, 1)


# --- own numbers a changed line leaves behind ----------------------------------------------


def _changed(line, **change):
    """``line`` as an edit form holds it before it is saved."""
    changed = ReqLine.objects.get(pk=line.pk)
    for name, value in change.items():
        setattr(changed, name, value)
    return changed


def _lost(venue, changed):
    return [one.text for one in moves.lost_numbers(venue.tree, changed)]


@pytest.mark.parametrize(
    "change, lost",
    [
        ({"reach": "here"}, ["Line: Socket 9"]),
        ({"reach": "areas"}, []),  # the league's number then holds for its competition areas
        ({"quantity": 2}, []),
    ],
)
def test_a_moved_line_names_the_own_numbers_it_leaves_behind(venue, change, lost):
    socket = venue.line(ROOT, "Socket")
    venue.differ("Line", socket, 9)

    assert _lost(venue, _changed(socket, **change)) == lost


def test_a_line_no_longer_counted_per_area_leaves_its_single_areas_behind(venue):
    lamp = venue.line("Arena", "Lamp")  # the file gave two single arenas their own number

    assert _lost(venue, _changed(lamp, basis="team")) == [
        "Arena, no. 2: Lamp not needed",
        "Arena, no. 3: Lamp 5",
    ]


def test_everyone_who_edits_the_list_of_a_deleted_number_is_told(venue, user, host):
    # The number is a single arena's, on the line's own competition area: its league's editors
    # and those of the levels above edit that list. Who edits two of them is told once.
    other = UserFactory()
    editors = [("Line", user), ("Junior", user), ("Line", other), (ROOT, host)]
    for node, who in [*editors, ("Soccer", UserFactory())]:
        ReqEditor.objects.create(node=venue.node(node), user=who)
    lost = moves.lost_numbers(venue.tree, _changed(venue.line("Arena", "Lamp"), basis="team"))

    told = moves.told(venue.tree, lost, actor=other)

    assert set(told) == {user, host}
    assert [one.text for one in told[user]] == [
        "Arena, no. 2: Lamp not needed",
        "Arena, no. 3: Lamp 5",
    ]


def test_the_own_number_of_a_part_goes_with_its_line(venue):
    socket = venue.line(ROOT, "Socket")
    lead = venue.line(ROOT, "Extension lead", part=True)
    venue.differ("Line", lead, 3)

    assert _lost(venue, _changed(socket, reach="here")) == ["Line: Extension lead 3"]


# --- last year's list ----------------------------------------------------------------------


def test_loading_keeps_a_copy_of_every_list_with_its_totals(venue):
    copies = {s.node.name: s for s in ReqSnapshot.objects.select_related("node")}

    assert set(copies) == {ROOT, "Line", "Soccer"}  # Junior has nothing of its own
    assert {s.kind for s in copies.values()} == {ReqSnapshot.Kind.LAST_YEAR}
    assert {s.label for s in copies.values()} == {"2026"}
    # The headings say how far each line reached when the file was loaded, as this year's page.
    assert [g["title"] for g in copies[ROOT].data["groups"]] == [
        "For every competition area below",
        "For every league below · Team area",
        f"Needed once for {ROOT} · League office",
    ]
    line = copies["Line"].data
    table = next(g for g in line["groups"] if g["title"] == "Team area")["lines"][0]
    assert (table["item"], table["total"], table["counting"]) == (
        "Table",
        "13",
        "1 per team, 2 spare",
    )
    assert [(p["item"], p["total"]) for p in table["parts"]] == [("Chair", "39")]
    arena = line["areas"][0]
    assert (arena["name"], arena["count"], arena["divisions"]) == ("Arena", 4, ["Entry"])
    assert [a["name"] for a in arena["areas"]] == ["Finals"]
    # One area of several differed, and the finals set-up added something: the copy keeps both.
    lamp = arena["lines"][0]
    assert [(single["no"], single["text"]) for single in lamp["singles"]] == [
        (2, "not needed"),
        (3, "5"),
    ]
    assert lamp["below"] == [{"name": "Finals", "adds": "1", "singles": []}]
    assert copies["Soccer"].data["areas"][0]["size"] == "2.43 m x 1.82 m"


def test_a_copy_keeps_a_single_area_of_the_same_areas_built_another_way(venue):
    chair = venue.line(ROOT, "Chair", part=False)
    venue.differ("Finals", chair, 3, field_no=1)  # the finals set-up has no number of its own

    arena = snapshots.content(venue.tree, venue.node("Line"))["areas"][0]

    received = next(row for row in arena["received"] if row["item"] == "Chair")
    assert received["below"] == [
        {"name": "Finals", "adds": "", "singles": [{"no": 1, "text": "3"}]}
    ]


def test_the_copy_holds_what_came_from_above(venue):
    line = ReqSnapshot.objects.get(node=venue.node("Line")).data

    assert [(r["item"], r["from"], r["total"], r["part"]) for r in line["received"]] == [
        ("Socket", ROOT, "6", False),  # 1 per 2 of 11 teams
        ("Extension lead", ROOT, "6", True),
    ]
    arena = line["areas"][0]
    assert [(r["item"], r["total"]) for r in arena["received"]] == [("Chair", "8")]
    assert arena["areas"][0]["received"] == []


# --- what the tree allows ------------------------------------------------------------------


@pytest.mark.parametrize(
    "parent, kind, allowed",
    [
        ("Junior", "level", True),
        ("Junior", "league", True),
        ("Junior", "area", False),
        ("Line", "league", False),
        ("Line", "area", True),
        ("Arena", "area", True),
        ("Finals", "area", False),  # two steps of areas, no more
        (None, "league", False),  # the top is a level
    ],
)
def test_what_can_sit_below_what(venue, parent, kind, allowed):
    node = ReqNode(
        tournament=venue.tournament, parent=parent and venue.node(parent), kind=kind, name="New"
    )

    if allowed:
        node.clean()
    else:
        with pytest.raises(ValidationError):
            node.clean()


@pytest.mark.parametrize(
    "node, reach, allowed",
    [
        (ROOT, "leagues", True),
        ("Line", "areas", True),
        ("Line", "leagues", False),
        ("Arena", "areas", False),
    ],
)
def test_how_far_a_line_reaches(venue, node, reach, allowed):
    table = venue.line(ROOT, "Table").item
    line = ReqLine(node=venue.node(node), item=table, reach=reach, place="office")

    if allowed:
        line.clean()
    else:
        with pytest.raises(ValidationError):
            line.clean()


def test_a_part_is_counted_where_its_line_is(venue):
    socket = venue.line(ROOT, "Socket")
    part = ReqLine(node=socket.node, parent=socket, item=socket.item, reach="here", place="office")

    part.clean()

    assert (part.reach, part.place, part.basis) == ("leagues", "team_area", "parent")


# --- how numbers are written ---------------------------------------------------------------


@pytest.mark.parametrize(
    "number, text",
    [(Decimal("2.00"), "2"), (Decimal("1.50"), "1.5"), (Decimal("100"), "100"), (None, "")],
)
def test_a_number_is_written_without_trailing_zeros(number, text):
    assert plain(number) == text


@pytest.mark.parametrize(
    "args, text",
    [
        ((2, "team", 1, 0, "pcs"), "2 per team"),
        ((1, "team", 4, 2, "pcs"), "1 per 4 teams, 2 spare"),
        ((Decimal("4.5"), "fixed", 1, 0, "m"), "4.5 m in total"),
        ((2, "parent", 1, 0, "pcs"), "2 per one"),
        ((3, "parent", 1, 0, "pcs", "Table"), "3 per Table"),
        ((1, "parent", 4, 0, "pcs", "Table"), "1 per 4 Tables"),
        ((1, "parent", 2, 0, "pcs", "Battery"), "1 per 2 Batteries"),
        ((1, "parent", 2, 0, "pcs", "Permanent markers"), "1 per 2 Permanent markers"),
        # A name that does not end in a letter is not bent into a plural.
        ((1, "parent", 2, 0, "pcs", "PA set (mixer)"), "1 per 2 of PA set (mixer)"),
    ],
)
def test_how_a_line_is_counted_in_words(args, text):
    assert counting(*args) == text
    assert amount(3, "m2") == "3 m²"


@pytest.mark.parametrize(
    "now, days_left, when",
    [
        # 15 March has begun in Tokyo while it is still the 14th in UTC.
        (datetime(2027, 3, 14, 15, 30, tzinfo=UTC), 0, "today"),
        (datetime(2027, 3, 3, 12, tzinfo=UTC), 12, "12 days left"),
        (datetime(2027, 3, 16, 12, tzinfo=UTC), -1, "1 day ago"),
    ],
)
def test_the_days_left_are_counted_in_the_tournaments_zone(venue, now, days_left, when):
    venue.tournament.timezone = "Asia/Tokyo"
    root = venue.node("Example Cup")
    root.due_on = date(2027, 3, 15)
    root.save()

    found = due.Due.of(venue.reload(), now)

    assert (found.days_left, found.when) == (days_left, when)
