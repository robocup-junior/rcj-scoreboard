"""Who sees which enquiry, and what the staff do with one: status, assignee, notes."""

import pytest
from django.core import mail
from django.urls import reverse

from core.enquiries import service
from core.enquiries.models import Enquiry
from core.tests.factories import UserFactory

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


@pytest.mark.parametrize(
    ("role", "hidden"),
    [
        ("host", set()),
        ("soccer.committee", {"rescue"}),
        ("rescue.committee", {"soccer"}),
    ],
)
def test_a_league_enquiry_is_for_that_leagues_volunteer_managers_and_the_organizers(
    client_for, tournament, enquiries, role, hidden
):
    """A volunteer's question goes to everyone who manages volunteers, also when it was put in
    another league; an enquiry about a league only to that league's managers."""
    client = client_for(role)
    shown = {key for key in enquiries if key not in hidden}

    assert _listed(client, tournament) == {enquiries[key].subject for key in shown}
    for key, enquiry in enquiries.items():
        page = client.get(_url("mail_enquiry_detail", tournament, pk=enquiry.pk))
        assert page.status_code == (200 if key in shown else 404), key
    assert client.get(_url("mail_enquiries", tournament)).context["nav_enquiry_count"] == len(shown)


def test_an_enquiry_of_another_tournament_is_not_found(host_client, tournament, enquiries):
    from core.tests.factories import TournamentFactory

    other = _open(TournamentFactory(), subject="Elsewhere")

    page = host_client.get(_url("mail_enquiry_detail", tournament, pk=other.pk))

    assert page.status_code == 404
    assert "Elsewhere" not in _listed(host_client, tournament)


def test_putting_an_enquiry_in_another_league_hands_it_over(client_for, tournament, enquiries):
    soccer, rescue = client_for("soccer.committee"), client_for("rescue.committee")
    enquiry = enquiries["soccer"]
    detail = _url("mail_enquiry_detail", tournament, pk=enquiry.pk)

    response = soccer.post(
        detail,
        {"action": "update", "status": "open", "category": "league", "sport": "rescue"},
    )

    assert response["Location"] == _url("mail_enquiries", tournament)
    assert soccer.get(detail).status_code == 404
    assert rescue.get(detail).status_code == 200


def test_a_league_enquiry_without_its_league_is_not_saved(host_client, tournament, enquiries):
    enquiry = enquiries["general"]

    response = host_client.post(
        _url("mail_enquiry_detail", tournament, pk=enquiry.pk),
        {"action": "update", "status": "open", "category": "league", "sport": ""},
    )

    assert "Choose the league." in response.content.decode()
    enquiry.refresh_from_db()
    assert enquiry.category == Category.GENERAL


def test_status_and_assignee_are_saved_and_the_list_follows(
    host_client, host, tournament, enquiries
):
    enquiry = enquiries["general"]

    host_client.post(
        _url("mail_enquiry_detail", tournament, pk=enquiry.pk),
        {"action": "update", "status": "in_progress", "assignee": host.pk, "category": "general"},
    )

    enquiry.refresh_from_db()
    assert (enquiry.status, enquiry.assignee) == (Status.IN_PROGRESS, host)
    assert "Parking" not in _listed(host_client, tournament)
    assert _listed(host_client, tournament, status="in_progress") == {"Parking"}
    assert _listed(host_client, tournament, status="in_progress", assigned="me") == {"Parking"}
    assert _listed(host_client, tournament, status="in_progress", assigned="nobody") == set()
    # Done with: it no longer counts as waiting in the sidebar.
    before = host_client.get(_url("mail_enquiries", tournament)).context["nav_enquiry_count"]
    host_client.post(
        _url("mail_enquiry_detail", tournament, pk=enquiry.pk),
        {"action": "update", "status": "closed", "assignee": host.pk, "category": "general"},
    )
    after = host_client.get(_url("mail_enquiries", tournament)).context["nav_enquiry_count"]
    assert (before, after) == (5, 4)


def test_only_someone_who_manages_volunteers_can_be_assigned(host_client, tournament, enquiries):
    enquiry = enquiries["general"]
    outsider = UserFactory()

    host_client.post(
        _url("mail_enquiry_detail", tournament, pk=enquiry.pk),
        {"action": "update", "status": "open", "assignee": outsider.pk, "category": "general"},
    )

    enquiry.refresh_from_db()
    assert enquiry.assignee is None


@pytest.mark.parametrize(
    ("key", "listed"),
    [
        ("soccer", {"host", "soccer.committee"}),
        ("question", {"host", "soccer.committee", "rescue.committee"}),
        ("general", {"host", "soccer.committee", "rescue.committee"}),
    ],
)
def test_an_enquiry_can_be_assigned_only_to_someone_who_sees_it(
    host_client, host, tournament, enquiries, key, listed
):
    from tests.helpers import make_caller

    users = {"host": host} | {
        role: make_caller(role, tournament) for role in ("soccer.committee", "rescue.committee")
    }
    detail = _url("mail_enquiry_detail", tournament, pk=enquiries[key].pk)

    choices = host_client.get(detail).context["update_form"].fields["assignee"].queryset
    assert set(choices) == {users[role] for role in listed}
    enquiry = enquiries[key]
    for role, user in users.items():
        host_client.post(
            detail,
            {
                "action": "update",
                "status": "open",
                "assignee": user.pk,
                "category": enquiry.category,
                "sport": enquiry.sport,
            },
        )
        enquiry.refresh_from_db()
        assert (enquiry.assignee == user) == (role in listed), role


def test_handing_an_enquiry_to_another_league_needs_an_assignee_there(
    client_for, tournament, enquiries
):
    from tests.helpers import make_caller

    keeper = make_caller("soccer.committee", tournament)
    enquiry = enquiries["soccer"]
    enquiry.assignee = keeper
    enquiry.save(update_fields=["assignee"])
    detail = _url("mail_enquiry_detail", tournament, pk=enquiry.pk)
    post = {"action": "update", "status": "open", "category": "league", "sport": "rescue"}
    soccer = client_for("soccer.committee")

    page = soccer.post(detail, post | {"assignee": keeper.pk})

    assert "does not see this enquiry" in page.content.decode()
    enquiry.refresh_from_db()
    assert (enquiry.sport, enquiry.assignee) == ("soccer", keeper)
    recipient = make_caller("rescue.committee", tournament)
    soccer.post(detail, post | {"assignee": recipient.pk})
    enquiry.refresh_from_db()
    assert (enquiry.sport, enquiry.assignee) == ("rescue", recipient)


def test_the_newest_enquiries_make_the_cut_even_when_message_times_tie(
    host_client, tournament, enquiries, monkeypatch
):
    monkeypatch.setattr("core.enquiries.views.PAGE", 2)
    first, second = enquiries["soccer"], enquiries["rescue"]
    for enquiry in (first, second, enquiries["question"]):
        enquiry.last_message_at = enquiries["question"].last_message_at
        enquiry.save(update_fields=["last_message_at"])

    page = host_client.get(_url("mail_enquiries", tournament))

    assert page.context["enquiries"] == [enquiries["question"], second]


def test_a_staff_note_is_kept_and_never_sent(host_client, host, tournament, enquiries):
    enquiry = enquiries["general"]

    host_client.post(
        _url("mail_enquiry_detail", tournament, pk=enquiry.pk),
        {"action": "note", "note-body": "Ask the venue first."},
    )

    note = enquiry.messages.last()
    assert (note.kind, note.author, note.body) == ("note", host, "Ask the venue first.")
    assert mail.outbox == []
    enquiry.refresh_from_db()
    assert enquiry.awaits_staff
    assert enquiry.status == Status.OPEN


def test_the_list_finds_an_enquiry_by_sender_and_category(host_client, tournament, enquiries):
    _open(tournament, from_email="grace@example.org", from_name="Grace", subject="Badge")

    assert _listed(host_client, tournament, q="grace") == {"Badge"}
    assert _listed(host_client, tournament, category="accommodation") == {"Hotel"}
