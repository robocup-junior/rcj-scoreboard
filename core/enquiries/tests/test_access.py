"""Who sees which enquiry, and what the staff do with one: status, assignee, notes."""

import pytest
from django.core import mail
from django.test import Client
from django.urls import reverse

from core.enquiries import service
from core.enquiries.models import Enquiry
from core.tests.factories import TournamentFactory, UserFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

Category, Status = Enquiry.Category, Enquiry.Status


def _open(tournament, **fields):
    return service.open_enquiry(
        tournament,
        **{
            "source": Enquiry.Source.FORM,
            "from_email": "ada@example.org",
            "body": "Where do I park?",
        }
        | fields,
    )


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _listed(client, tournament, **query):
    response = client.get(_url("mail_enquiries", tournament), query)
    return {enquiry.subject for enquiry in response.context["enquiries"]}


@pytest.fixture
def enquiries(tournament):
    return {
        "soccer": _open(tournament, category=Category.LEAGUE, sport="soccer", subject="Soccer"),
        "rescue": _open(tournament, category=Category.LEAGUE, sport="rescue", subject="Rescue"),
        "general": _open(tournament, subject="Parking"),
        "hotel": _open(tournament, category=Category.ACCOMMODATION, subject="Hotel"),
        "question": _open(
            tournament,
            source=Enquiry.Source.QUESTION,
            asker=UserFactory(),
            category=Category.LEAGUE,
            sport="rescue",
            subject="A volunteer asks",
        ),
    }


@pytest.mark.sweep
def test_a_league_enquiry_is_for_that_leagues_volunteer_managers_and_the_organizers(
    client_for, host_client, tournament, enquiries
):
    """A volunteer's question goes to everyone who manages volunteers, also when it was put in
    another league; an enquiry about a league only to that league's managers. Another
    tournament's enquiry is not found; the list finds by sender and category. One test of 1-2 s:
    it builds the five enquiries and three roles once."""
    for role, hidden in (
        ("host", set()),
        ("soccer.committee", {"rescue"}),
        ("rescue.committee", {"soccer"}),
    ):
        client = client_for(role)
        shown = {key for key in enquiries if key not in hidden}

        assert _listed(client, tournament) == {enquiries[key].subject for key in shown}, role
        # Detail pages are heavy: the hidden ones and one shown one (a question, which every
        # volunteer manager sees whatever league it was put in).
        for key in [*hidden, "question"]:
            page = client.get(_url("mail_enquiry_detail", tournament, pk=enquiries[key].pk))
            assert page.status_code == (200 if key in shown else 404), (role, key)
        count = client.get(_url("mail_enquiries", tournament)).context["nav_enquiry_count"]
        assert count == len(shown), role

    other = _open(TournamentFactory(), subject="Elsewhere")
    assert host_client.get(_url("mail_enquiry_detail", tournament, pk=other.pk)).status_code == 404
    assert "Elsewhere" not in _listed(host_client, tournament)

    _open(tournament, from_email="grace@example.org", from_name="Grace", subject="Badge")
    assert _listed(host_client, tournament, q="grace") == {"Badge"}
    assert _listed(host_client, tournament, category="accommodation") == {"Hotel"}


def test_staff_edit_status_assignee_league_and_notes(
    host_client, host, tournament, enquiries, monkeypatch
):
    """Assignees must see the enquiry; moving it to another league hands it over; a staff
    note is kept and never sent. One test of 2-3 s: it builds the world once."""
    soccer_user = make_caller("soccer.committee", tournament)
    users = {"host": host, "soccer.committee": soccer_user} | {
        "rescue.committee": make_caller("rescue.committee", tournament)
    }

    def post(client, enquiry, **fields):
        form = {"action": "update", "status": "open", "category": enquiry.category}
        response = client.post(
            _url("mail_enquiry_detail", tournament, pk=enquiry.pk), form | fields
        )
        enquiry.refresh_from_db()
        return response

    # Assignable only to those who see the enquiry (managers of volunteers of its league).
    for key, listed in (
        ("soccer", {"host", "soccer.committee"}),
        ("general", set(users)),
    ):
        enquiry = enquiries[key]
        detail = _url("mail_enquiry_detail", tournament, pk=enquiry.pk)
        choices = host_client.get(detail).context["update_form"].fields["assignee"].queryset
        assert set(choices) == {users[role] for role in listed}, key
        if key == "general":  # the choices are the rule; posting to each is the soccer case
            continue
        for role, user in users.items():
            post(host_client, enquiry, assignee=user.pk, sport=enquiry.sport)
            assert (enquiry.assignee == user) == (role in listed), (key, role)

    general = enquiries["general"]
    post(host_client, general, assignee=UserFactory().pk)
    assert general.assignee is None, "an outsider was assigned"

    # A league enquiry needs its league.
    page = post(host_client, general, category="league", sport="")
    assert "Choose the league." in page.content.decode()
    assert general.category == Category.GENERAL

    # Status and assignee are saved and the list follows; closing it stops it waiting.
    post(host_client, general, status="in_progress", assignee=host.pk)
    assert (general.status, general.assignee) == (Status.IN_PROGRESS, host)
    assert "Parking" not in _listed(host_client, tournament)
    assert _listed(host_client, tournament, status="in_progress") == {"Parking"}
    assert _listed(host_client, tournament, status="in_progress", assigned="me") == {"Parking"}
    assert _listed(host_client, tournament, status="in_progress", assigned="nobody") == set()
    count = lambda: host_client.get(_url("mail_enquiries", tournament)).context["nav_enquiry_count"]  # noqa: E731
    before = count()
    post(host_client, general, status="closed", assignee=host.pk)
    assert (before, count()) == (5, 4)

    # A staff note is kept, never sent, and the enquiry still awaits staff.
    hotel = enquiries["hotel"]
    host_client.post(
        _url("mail_enquiry_detail", tournament, pk=hotel.pk),
        {"action": "note", "note-body": "Ask the venue first."},
    )
    note = hotel.messages.last()
    assert (note.kind, note.author, note.body) == ("note", host, "Ask the venue first.")
    assert mail.outbox == []
    hotel.refresh_from_db()
    assert hotel.awaits_staff
    assert hotel.status == Status.OPEN

    # The newest enquiries make the page cut even when message times tie.
    monkeypatch.setattr("core.enquiries.views.PAGE", 2)
    first, second = enquiries["soccer"], enquiries["rescue"]
    for enquiry in (first, second, enquiries["question"]):
        enquiry.last_message_at = enquiries["question"].last_message_at
        enquiry.save(update_fields=["last_message_at"])
    page = host_client.get(_url("mail_enquiries", tournament))
    assert page.context["enquiries"] == [enquiries["question"], second]

    # Putting a soccer enquiry in rescue needs a rescue assignee; then the leagues swap access.
    soccer = Client()
    soccer.force_login(soccer_user)
    rescue = Client()
    rescue.force_login(users["rescue.committee"])
    first.assignee = soccer_user
    first.save(update_fields=["assignee"])
    move = {"category": "league", "sport": "rescue"}
    page = post(soccer, first, **move, assignee=soccer_user.pk)
    assert "does not see this enquiry" in page.content.decode()
    assert (first.sport, first.assignee) == ("soccer", soccer_user)
    response = post(soccer, first, **move, assignee=users["rescue.committee"].pk)
    detail = _url("mail_enquiry_detail", tournament, pk=first.pk)
    assert response["Location"] == _url("mail_enquiries", tournament)
    assert (first.sport, first.assignee) == ("rescue", users["rescue.committee"])
    assert soccer.get(detail).status_code == 404
    assert rescue.get(detail).status_code == 200
