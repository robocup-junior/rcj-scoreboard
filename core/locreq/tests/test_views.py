"""Who changes what in the venue requirements, and what the pages do with a post.

Which role reaches which page is in ``core/tests/access_matrix_declarations/venue.py``.
"""

from datetime import date

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from core import mixins, scopes
from core.concurrency import token_for
from core.locreq import access, listfile
from core.locreq.models import (
    ReqDifference,
    ReqEditor,
    ReqItem,
    ReqLine,
    ReqNode,
    ReqOrderStatus,
)
from core.locreq.order import order_rows
from core.locreq.tests.conftest import EXAMPLE
from core.mail.models import OutboundEmail
from core.tests.factories import UserFactory
from core.web import crud

pytestmark = pytest.mark.django_db

ROOT = "Example Cup"


def _url(tournament, name, pk=None, query=""):
    kwargs = {"slug": tournament.slug} | ({"pk": pk} if pk else {})
    return reverse(f"tournament:{name}", kwargs=kwargs) + query


def _node_url(venue, name, node, query=""):
    return _url(venue.tournament, name, venue.node(node).pk, query)


# --- who edits what ------------------------------------------------------------------------


@pytest.mark.parametrize(
    "node, may",
    [("Line", True), ("Arena", True), ("Finals", True), ("Soccer", False), ("Junior", False)],
)
def test_an_editor_edits_their_node_and_everything_below_it(venue, node, may):
    editor_of = {venue.node("Line").pk}

    assert access.may_edit(venue.tree, venue.node(node), editor_of) is may


@pytest.mark.parametrize(
    "who, name, node, query, status",
    [
        ("editor", "locreq_node", "Soccer", "", 200),  # everyone on the list reads all of it
        ("editor", "locreq_line_add", "Field", "", 403),  # another league's
        ("editor", "locreq_node_add", "Line", "", 200),  # a competition area
        ("editor", "locreq_node_edit", "Arena", "", 200),
        ("editor", "locreq_node_edit", "Line", "", 403),  # the organizers build the leagues
        ("editor", "locreq_node_add", "Junior", "?kind=league", 403),
        ("host", "locreq_node_add", "Junior", "?kind=league", 200),
        ("host", "locreq_node_edit", "Arena", "", 403),  # the areas are the editors'
    ],
)
def test_who_opens_which_form(venue, line_editor, organizer, who, name, node, query, status):
    client = line_editor if who == "editor" else organizer

    response = client.get(_node_url(venue, name, node, query))

    assert response.status_code == status


def test_editing_a_list_is_a_link_to_its_private_tournament(venue, line_editor, user):
    pk = venue.tournament.pk

    assert scopes.is_linked_to(user, venue.tournament.slug)
    assert scopes.own_tournament_roles(user) == {pk: [scopes.VENUE_EDITOR_ROLE]}
    assert not scopes.has_link_beyond_roles(user, pk)


# --- a node's own number for a line from above ---------------------------------------------


def _differ(client, venue, node, line, **data):
    url = _node_url(venue, "locreq_difference", node)
    return client.post(url, {"line": line.pk, "field_no": "0", "action": "set", **data})


def test_a_league_sets_its_own_number(venue, line_editor, user):
    socket = venue.line(ROOT, "Socket")

    response = _differ(line_editor, venue, "Line", socket, quantity="1,5")

    assert response.status_code == 302
    difference = ReqDifference.objects.get(line=socket)
    assert (difference.node.name, difference.updated_by) == ("Line", user)
    assert venue.reload().total(socket) == 14  # 1.5 per 2 of 11 teams is 9, and Soccer's 5


@pytest.mark.parametrize(
    "action, total",
    [("not_needed", 5), ("clear", 11)],
)
def test_a_league_needs_none_or_takes_the_line_as_it_is_again(venue, line_editor, action, total):
    socket = venue.line(ROOT, "Socket")
    current = venue.differ("Line", socket, 4)

    response = _differ(line_editor, venue, "Line", socket, action=action, token=token_for(current))

    assert response.status_code == 302
    assert venue.reload().total(socket) == total


def test_a_number_someone_else_changed_meanwhile_is_not_overwritten(venue, line_editor):
    socket = venue.line(ROOT, "Socket")
    current = venue.differ("Line", socket, 4)
    shown = token_for(current)
    current.quantity = 3
    current.save()

    response = _differ(line_editor, venue, "Line", socket, quantity="9", token=shown)

    assert response.status_code == 409
    current.refresh_from_db()
    assert current.quantity == 3
    # What was typed stays in its form, and the link goes to the line as it is now.
    assert response.context["latest_url"] == _node_url(
        venue, "locreq_node", "Line", f"#line-{socket.pk}"
    )
    page = response.content.decode()
    assert 'name="quantity" min="0" step="any" value="9"' in page
    assert f'name="token" value="{shown}"' in page  # saving it again is refused again


def test_a_number_that_is_refused_leaves_the_page_as_stored(venue, line_editor):
    socket = venue.line(ROOT, "Socket")
    current = venue.differ("Line", socket, 4)

    response = _differ(
        line_editor, venue, "Line", socket, quantity="a few", token=token_for(current)
    )

    assert response.status_code == 400
    assert response.context["view"].tree.quantity_at(socket, venue.node("Line")) == 4


@pytest.mark.parametrize(
    "node, owner, item, data, status",
    [
        ("Line", ROOT, "Socket", {"quantity": "a few"}, 400),
        ("Line", ROOT, "Socket", {"quantity": "-1"}, 400),
        ("Line", ROOT, "Socket", {"action": "halve"}, 400),
        ("Line", ROOT, "Socket", {"field_no": "1", "quantity": "2"}, 404),  # no single leagues
        ("Arena", ROOT, "Socket", {"quantity": "2"}, 404),  # counted per league
        ("Arena", "Arena", "Lamp", {"pick": "1", "quantity": "2"}, 400),  # which area?
        ("Arena", "Arena", "Lamp", {"field_no": "5", "quantity": "2"}, 404),  # there are four
        ("Arena", "Arena", "Lamp", {"pick": "1", "field_no": "5", "quantity": "2"}, 400),
        # No. 3 has its number: the form that picks a number adds one, it never overwrites.
        ("Arena", "Arena", "Lamp", {"pick": "1", "field_no": "3", "quantity": "2"}, 400),
    ],
)
def test_a_number_that_is_refused(venue, line_editor, node, owner, item, data, status):
    line = venue.line(owner, item)
    before = venue.tree.total(line)

    response = _differ(line_editor, venue, node, line, **data)

    assert response.status_code == status
    assert venue.reload().total(line) == before


# --- levels, leagues and competition areas -------------------------------------------------


@pytest.mark.parametrize(
    "who, below, query, data, kind",
    [
        ("host", "Junior", "", {"short_name": ""}, "level"),
        ("host", "Junior", "?kind=league", {"short_name": "NW"}, "league"),
        ("editor", "Line", "", {"count": "2"}, "area"),
        ("editor", "Arena", "", {"count": "1"}, "area"),  # the same area, used another way
    ],
)
def test_what_is_added_below_a_node(venue, line_editor, organizer, who, below, query, data, kind):
    client = line_editor if who == "editor" else organizer

    response = client.post(
        _node_url(venue, "locreq_node_add", below, query), {"name": "New"} | data
    )

    assert response.status_code == 302, response.context["form"].errors
    new = ReqNode.objects.get(tournament=venue.tournament, name="New")
    assert (new.kind, new.parent.name) == (kind, below)


def test_an_area_used_another_way_has_no_uses_of_its_own(venue, line_editor):
    response = line_editor.get(_node_url(venue, "locreq_node_add", "Finals"))

    assert response.status_code == 404


@pytest.mark.parametrize(
    "node, typed, holds, gone",
    [
        ("Arena", "", "", False),  # lines and a use below it: the name is typed
        ("Arena", "Arena", "", True),
        ("Field", "", "", True),  # nothing to lose
        ("Field", "", "a number of its own", False),
        ("Field", "", "a tick", False),
        ("Field", "", "a tick taken back", True),
    ],
)
def test_deleting_what_holds_something_asks_for_its_name(
    venue, line_editor, node, typed, holds, gone
):
    if node == "Field":
        ReqEditor.objects.create(node=venue.node("Soccer"), user=ReqEditor.objects.get().user)
    socket = venue.line(ROOT, "Socket")
    if holds == "a number of its own":
        venue.differ(node, socket, 3)
    elif holds.startswith("a tick"):
        ReqOrderStatus.objects.create(
            item=socket.item,
            unit=socket.unit,
            node=venue.node(node),
            acquired_at=timezone.now() if holds == "a tick" else None,
        )

    line_editor.post(_node_url(venue, "locreq_node_delete", node), {"confirm_name": typed})

    names = set(ReqNode.objects.filter(tournament=venue.tournament).values_list("name", flat=True))
    assert (node not in names) is gone
    assert ("Finals" not in names) is (gone and node == "Arena")


def test_an_editor_named_while_the_delete_waited_is_not_lost_unasked(venue, organizer, monkeypatch):
    junior = venue.node("Junior")
    for league in ReqNode.objects.filter(parent=junior):
        league.delete()  # an empty level: nothing to type a name for
    lock = crud.lock_tournament

    def named_meanwhile(pk):
        # The set-up page names an editor after this request looked, before its lock.
        ReqEditor.objects.create(node=junior, user=UserFactory())
        return lock(pk)

    monkeypatch.setattr(crud, "lock_tournament", named_meanwhile)
    organizer.post(_node_url(venue, "locreq_node_delete", "Junior"), {"confirm_name": ""})

    assert ReqEditor.objects.filter(node=junior).exists()


def test_a_single_area_number_someone_took_away_keeps_what_was_typed(venue, line_editor):
    lamp = venue.line("Arena", "Lamp")
    third = ReqDifference.objects.get(line=lamp, field_no=3)
    shown = token_for(third)
    third.delete()
    venue.reload()

    refused = _differ(line_editor, venue, "Arena", lamp, field_no="3", quantity="9", token=shown)

    page = refused.content.decode()
    assert refused.status_code == 409
    assert 'name="field_no" min="1" max="4" step="1" value="3"' in page
    assert 'name="quantity" min="0" step="any" value="9"' in page
    assert f'name="token" value="{shown}"' in page
    # Saving what the page holds is checked against what the person saw, and refused again.
    again = _differ(
        line_editor, venue, "Arena", lamp, pick="1", field_no="3", quantity="9", token=shown
    )
    assert again.status_code == 409
    assert not ReqDifference.objects.filter(line=lamp, field_no=3).exists()


def test_the_one_area_left_still_changes_its_own_number(venue, line_editor):
    arena = venue.node("Arena")
    arena.count = 1
    arena.save()
    venue.differ("Arena", venue.line("Arena", "Lamp"), 5, field_no=1)

    page = line_editor.get(_node_url(venue, "locreq_node", "Arena")).content.decode()

    assert 'name="field_no" value="1"' in page
    assert 'name="pick"' not in page  # with one area there is no other to pick


def test_a_part_saved_while_its_line_moved_does_not_move_back(venue, line_editor, monkeypatch):
    table, chair = venue.line("Line", "Table"), venue.line("Line", "Chair", part=True)
    url = _url(venue.tournament, "locreq_line_edit", chair.pk)
    form = line_editor.get(url).context["form"]
    data = {name: form[name].value() for name in form.fields if form[name].value() is not None}
    lock = mixins.lock_tournament

    def moved_meanwhile(pk):
        # Another editor's save moves the line after this request read the part, before its lock.
        for line in ReqLine.objects.filter(pk__in=[table.pk, chair.pk]):
            line.place = ReqLine.Place.OFFICE
            line.save()
        return lock(pk)

    monkeypatch.setattr(mixins, "lock_tournament", moved_meanwhile)
    response = line_editor.post(url, {**data, "quantity": "5"})

    assert response.status_code == 409
    chair.refresh_from_db()
    assert (chair.place, chair.quantity) == (ReqLine.Place.OFFICE, 3)


def _move(client, venue, line, **data):
    """Post the edit form of ``line`` as its page shows it, with ``data`` changed."""
    url = _url(venue.tournament, "locreq_line_edit", line.pk)
    form = client.get(url).context["form"]
    shown = {name: form[name].value() for name in form.fields if form[name].value() is not None}
    return client.post(url, {**shown, **data})


@pytest.fixture
def moved_socket(venue, host, line_editor):
    """The top level's socket line, which the league Line gave its own number for; ``host``
    edits the top level."""
    ReqEditor.objects.create(node=venue.node(ROOT), user=host)
    socket = venue.line(ROOT, "Socket")
    return socket, venue.differ("Line", socket, 9)


def test_moving_a_line_asks_before_it_deletes_own_numbers(venue, organizer, user, moved_socket):
    socket, own = moved_socket

    asked = _move(organizer, venue, socket, reach="here", place="team_area")

    page = asked.content.decode()
    assert asked.status_code == 200
    assert "Line: Socket 9" in page
    assert user.email in page  # who is told
    socket.refresh_from_db()
    assert socket.reach == "leagues"
    assert ReqDifference.objects.filter(pk=own.pk).exists()

    note = "Sockets are now ordered once for the hall <b>."
    shown = {"lost": asked.context["lost_key"], "lost_note": note}
    done = _move(organizer, venue, socket, reach="here", place="team_area", **shown)

    assert done.status_code == 302
    socket.refresh_from_db()
    assert socket.reach == "here"
    assert not ReqDifference.objects.filter(pk=own.pk).exists()
    [mail] = OutboundEmail.objects.filter(subject__contains="deleted")  # not to who did it
    assert mail.to_email == user.email
    assert "Line: Socket 9" in mail.html_body
    assert "ordered once for the hall &lt;b&gt;." in mail.html_body


@pytest.mark.parametrize(
    "confirm",
    [
        {"lost": "0", "lost_note": "why"},  # another list of numbers than the page showed
        {"lost_note": " "},  # nothing to tell the league
        {"lost_note": "why", "changed": True},  # the league changed its number meanwhile
    ],
)
def test_a_move_that_is_not_confirmed_changes_nothing(venue, organizer, moved_socket, confirm):
    socket, own = moved_socket
    asked = _move(organizer, venue, socket, reach="here", place="team_area")
    shown = {"lost": asked.context["lost_key"], **confirm}
    if shown.pop("changed", False):
        own.quantity = 12
        own.save()

    response = _move(organizer, venue, socket, reach="here", place="team_area", **shown)

    assert response.status_code == 200
    assert f"Line: Socket {own.quantity}" in response.content.decode()
    socket.refresh_from_db()
    assert socket.reach == "leagues"
    assert ReqDifference.objects.filter(pk=own.pk).exists()
    assert not OutboundEmail.objects.filter(subject__contains="deleted").exists()


def test_a_number_someone_took_away_meanwhile_is_not_set_again(venue, line_editor):
    socket = venue.line(ROOT, "Socket")
    current = venue.differ("Line", socket, 4)
    shown = token_for(current)
    current.delete()

    response = _differ(line_editor, venue, "Line", socket, quantity="9", token=shown)

    assert response.status_code == 409
    assert not ReqDifference.objects.filter(line=socket).exists()


# --- the order list ------------------------------------------------------------------------


def _tick(client, venue, row, **data):
    url = _url(venue.tournament, "locreq_order")
    shown = {"key": row.key, "step": "acquired", "done": "1", "total": str(row.total)}
    return client.post(url, {**shown, **data})


def _chairs(venue):
    return next(row for row in order_rows(venue.reload()) if row.name == "Chair")


def test_the_organizers_tick_and_untick_a_row(venue, organizer, host):
    _tick(organizer, venue, _chairs(venue))

    status = ReqOrderStatus.objects.get()
    assert (status.acquired_by, status.set_up_at) == (host, None)
    assert status.acquired_total == 61  # what the row asked for when it was ticked

    _tick(organizer, venue, _chairs(venue), done="0", token=token_for(status))

    status.refresh_from_db()
    assert (status.acquired_at, status.acquired_by, status.acquired_total) == (None, None, None)


def test_a_tick_is_for_the_total_the_page_showed(venue, organizer):
    shown = _chairs(venue)
    ReqLine.objects.create(node=venue.node("Soccer"), item=shown.item, quantity=3)

    response = _tick(organizer, venue, shown)

    page = response.content.decode()
    assert response.status_code == 409
    assert "Chair asks for 64 now, not 61" in page
    assert "{#" not in page  # a template comment over two lines would be printed
    assert not ReqOrderStatus.objects.exists()


def test_a_row_with_the_longest_size_can_be_ticked(venue, organizer):
    # Compared without case, "ß" is "ss": the row's kind is longer than what was typed.
    size = "ß" * 300
    ReqLine.objects.create(
        node=venue.node("Soccer"), item=_chairs(venue).item, quantity=3, specification=size
    )
    row = next(row for row in order_rows(venue.reload()) if row.specification == size)

    _tick(organizer, venue, row)

    assert ReqOrderStatus.objects.get().acquired_total == 3


def test_a_tick_someone_else_changed_meanwhile_is_not_overwritten(venue, organizer):
    _tick(organizer, venue, _chairs(venue))
    status = ReqOrderStatus.objects.get()
    shown = token_for(status)
    status.save()

    response = _tick(organizer, venue, _chairs(venue), step="set_up", token=shown)

    assert response.status_code == 409
    assert "Open latest version in a new tab" in response.content.decode()
    status.refresh_from_db()
    assert status.set_up_at is None


# --- set-up --------------------------------------------------------------------------------


def _setup(client, tournament, **data):
    return client.post(_url(tournament, "locreq_setup"), data)


def _upload(raw: bytes = b""):
    return SimpleUploadedFile("list.json", raw or EXAMPLE.read_bytes(), "application/json")


def test_the_whole_list_is_deleted_and_a_file_loads_again(venue, host_client):
    tournament = venue.tournament

    host_client.post(_node_url(venue, "locreq_node_delete", ROOT), {"confirm_name": ROOT})

    assert not listfile.has_list(tournament)
    assert not ReqItem.objects.filter(tournament=tournament).exists()
    response = _setup(host_client, tournament, action="load", list_file=_upload())
    assert response.status_code == 302
    assert ReqNode.objects.filter(tournament=tournament).count() == 7


def test_a_tournament_with_a_list_can_be_deleted(venue):
    venue.tournament.delete()

    assert not ReqItem.objects.exists()


@pytest.mark.parametrize("action", ["start", "load"])
def test_a_tournament_has_one_list(venue, organizer, action):
    response = _setup(organizer, venue.tournament, action=action, list_file=_upload())

    assert response.status_code == 400
    assert ReqNode.objects.filter(tournament=venue.tournament).count() == 7


def test_an_editor_is_named_by_e_mail_once(venue, organizer, host):
    line = venue.node("Line")
    data = {"action": "editor_add", "node": line.pk, "email": "New.Editor@example.test"}

    _setup(organizer, venue.tournament, **data)
    _setup(organizer, venue.tournament, **data)

    editor = ReqEditor.objects.get(node=line)
    assert (editor.user.email.lower(), editor.added_by) == ("new.editor@example.test", host)
    # The new editor is told once, with what they edit and where.
    [mail] = OutboundEmail.objects.filter(to_email__iexact="new.editor@example.test")
    assert "League Requirements Editor of Line" in mail.html_body
    assert _url(venue.tournament, "locreq") in mail.html_body


def test_editors_read_each_others_addresses(venue, line_editor, user):
    page = line_editor.get(_url(venue.tournament, "locreq")).content.decode()

    assert user.email in page


@pytest.mark.parametrize(
    "node, email, active",
    [
        ("Arena", "someone@example.test", True),  # a level or a league, not a single area
        ("Line", "not an address", True),
        ("Line", "gone@example.test", False),
    ],
)
def test_an_editor_who_is_refused(venue, organizer, node, email, active):
    UserFactory(email="gone@example.test", is_active=active)

    response = _setup(
        organizer,
        venue.tournament,
        action="editor_add",
        node=venue.node(node).pk,
        email=email,
    )

    assert response.status_code == 400
    assert not ReqEditor.objects.exists()


def test_an_editor_is_removed(venue, line_editor, organizer):
    editor = ReqEditor.objects.get()

    _setup(organizer, venue.tournament, action="editor_remove", editor=editor.pk)

    assert not ReqEditor.objects.exists()


# --- the due date and the mark that a list is complete ---------------------------------------


def test_the_organizers_set_the_day_the_lists_are_due(venue, organizer, line_editor):
    root = venue.node("Example Cup")

    response = _setup(
        organizer, venue.tournament, action="due", due_on="2027-03-15", token=token_for(root)
    )

    root.refresh_from_db()
    assert (response.status_code, root.due_on) == (302, date(2027, 3, 15))
    # The league reads the day on its list, and that the list stays open after it.
    page = line_editor.get(_node_url(venue, "locreq_node", "Line")).content.decode()
    assert "due by 15 March 2027" in page and "can still be changed after that day" in page


@pytest.mark.parametrize(
    "typed, stale, status",
    [
        ("15.03.2027", False, 400),  # not a date the field sends
        ("2027-04-01", True, 409),  # someone saved the top level since the page was shown
    ],
)
def test_a_due_date_that_is_refused_keeps_what_was_typed(venue, organizer, typed, stale, status):
    root = venue.node("Example Cup")
    token = token_for(root)
    if stale:
        root.save()

    response = _setup(organizer, venue.tournament, action="due", due_on=typed, token=token)

    root.refresh_from_db()
    assert (response.status_code, root.due_on) == (status, None)
    assert f'value="{typed}"' in response.content.decode()


def _complete(client, venue, node, done="1", token=None):
    data = {"done": done, "token": token_for(node) if token is None else token}
    return client.post(_node_url(venue, "locreq_complete", node.name), data)


@pytest.mark.parametrize("who", ["line_editor", "organizer"])
def test_a_league_marks_its_list_complete_and_reopens_it(venue, line_editor, organizer, who):
    client, line = {"line_editor": line_editor, "organizer": organizer}[who], venue.node("Line")

    _complete(client, venue, line)

    line.refresh_from_db()
    assert line.complete_at and line.complete_by_id == int(client.session["_auth_user_id"])
    # The list stays open: its editor still reaches the form of a new line.
    assert line_editor.get(_node_url(venue, "locreq_line_add", "Line")).status_code == 200

    _complete(client, venue, line, done="0")

    line.refresh_from_db()
    assert (line.complete_at, line.complete_by) == (None, None)


@pytest.mark.parametrize(
    "node, stale, status",
    [
        ("Soccer", False, 403),  # another league's list
        ("Arena", False, 404),  # a competition area has no mark of its own
        ("Line", True, 409),  # the league was changed since the page was shown
    ],
)
def test_a_mark_that_is_refused(venue, line_editor, node, stale, status):
    target = venue.node(node)
    token = token_for(target)
    if stale:
        target.save()

    response = _complete(line_editor, venue, target, token=token)

    target.refresh_from_db()
    assert (response.status_code, target.complete_at) == (status, None)
