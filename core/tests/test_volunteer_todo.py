"""The volunteer to-dos of the tournament's list (``core.people.todo``, Shape 9): each counts what
the viewer may act on, reaches only people who may act on it, comes back after a dismissal when
something new arrives, and the dashboard's Volunteers filter keeps only them."""

import pytest
from django.test import Client
from django.urls import reverse

from core.enquiries import service
from core.enquiries.models import Enquiry
from core.people.approval_models import ApprovalMode, Side
from core.people.models import Person
from core.scopes import staff_snapshot
from core.setup.todo import tournament_todo
from core.tests.factories import LeagueFactory, make_applicant
from core.tests.test_approval_rules import group_member
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

APPLICATIONS, HELD, QUESTIONS, NOTICES = (
    "volunteers:applications",
    "volunteers:held",
    "volunteers:questions",
    "volunteers:notices",
)


def _volunteer_items(tournament, user):
    """``{key: item}`` of ``user``'s volunteer to-dos."""
    grouped = tournament_todo(tournament, staff=staff_snapshot(user, tournament), user=user)
    return {
        item.key: item
        for items in grouped.values()
        for item in items
        if item.key.startswith("volunteers:")
    }


def _titles(tournament, user):
    return {key: item.title for key, item in _volunteer_items(tournament, user).items()}


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _client(user):
    client = Client()
    client.force_login(user)
    return client


def _decide(client, tournament, person, decision):
    url = _url("application_decide", tournament, pk=person.pk)
    return client.post(url, {"decision": decision})


def _question(tournament, **fields):
    return service.open_enquiry(
        tournament,
        **{"source": Enquiry.Source.FORM, "from_email": "ada@example.org", "body": "Parking?"}
        | fields,
    )


def test_applications_count_only_those_the_viewer_decides(tournament, host):
    soccer = make_caller("soccer.committee", tournament)
    rescue = make_caller("rescue.committee", tournament)
    member = group_member(tournament, Side.LOCAL.value)
    # Two offer to referee (soccer); one wishes only a role of no sport, which organizers and
    # groups decide but no committee.
    applicants = [make_applicant(tournament=tournament) for _ in range(2)]
    make_applicant(
        tournament=tournament,
        referee=False,
        preferred_roles=[{"role_name": "Photographer", "league": None, "rank": 1}],
    )
    make_applicant(tournament=tournament, status=Person.Status.APPROVED)  # decided already

    assert _titles(tournament, host)[APPLICATIONS] == "3 applications wait for your decision"
    assert _titles(tournament, member)[APPLICATIONS] == "3 applications wait for your decision"
    assert _titles(tournament, soccer)[APPLICATIONS] == "2 applications wait for your decision"
    assert APPLICATIONS not in _titles(tournament, rescue)  # not their sport
    assert APPLICATIONS not in _titles(tournament, applicants[0].user)
    # Only organizers and committees reach the Volunteer applications page.
    assert _volunteer_items(tournament, member)[APPLICATIONS].url.endswith("#decide")
    assert _volunteer_items(tournament, soccer)[APPLICATIONS].url == _url(
        "applications", tournament
    )


def test_waiting_and_held_applications_are_counted_apart_each_with_its_tab(
    tournament, host, host_client
):
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.save(update_fields=["approval_mode"])
    committee = make_caller("soccer.committee", tournament)
    person = make_applicant(tournament=tournament)
    make_applicant(tournament=tournament)

    _decide(host_client, tournament, person, "approve")

    person.refresh_from_db()
    assert person.status == Person.Status.HELD
    # The held one waits only for the side that confirms it, not for the side that held it.
    assert _titles(tournament, host) == {APPLICATIONS: "1 application waits for your decision"}
    items = _volunteer_items(tournament, committee)
    assert items[APPLICATIONS].title == "1 application waits for your decision"
    assert items[APPLICATIONS].url == _url("applications", tournament)
    assert items[HELD].title == "1 held application waits for your confirmation"
    assert items[HELD].url == _url("applications_held", tournament)


def test_a_dismissed_applications_item_comes_back_with_a_new_application(
    tournament, host, host_client
):
    make_applicant(tournament=tournament)
    response = host_client.post(_url("todo_dismiss", tournament), {"key": APPLICATIONS})
    assert response.status_code == 302
    assert _volunteer_items(tournament, host)[APPLICATIONS].dismissed

    make_applicant(tournament=tournament)

    item = _volunteer_items(tournament, host)[APPLICATIONS]
    assert not item.dismissed
    assert item.title == "2 applications wait for your decision"


def test_an_organizers_dismissal_hides_nothing_from_other_approvers(tournament, host, host_client):
    soccer = make_caller("soccer.committee", tournament)
    member = group_member(tournament, Side.LOCAL.value)
    make_applicant(tournament=tournament)

    host_client.post(_url("todo_dismiss", tournament), {"key": APPLICATIONS})

    assert _volunteer_items(tournament, host)[APPLICATIONS].dismissed
    assert not _volunteer_items(tournament, soccer)[APPLICATIONS].dismissed
    assert not _volunteer_items(tournament, member)[APPLICATIONS].dismissed


def test_questions_count_those_the_viewer_answers_that_wait_for_a_reply(tournament, host):
    soccer = make_caller("soccer.committee", tournament)
    member = group_member(tournament, Side.LOCAL.value)
    _question(tournament, category=Enquiry.Category.LEAGUE, sport="soccer")
    _question(tournament, category=Enquiry.Category.LEAGUE, sport="rescue")
    _question(tournament)
    answered = _question(tournament)
    answered.awaits_staff = False
    answered.save(update_fields=["awaits_staff"])
    closed = _question(tournament)
    closed.status = Enquiry.Status.CLOSED
    closed.save(update_fields=["status"])

    assert _titles(tournament, host)[QUESTIONS] == "3 questions wait for a reply"
    assert _titles(tournament, soccer)[QUESTIONS] == "2 questions wait for a reply"
    # An approval group decides applications; it does not answer the enquiries.
    assert QUESTIONS not in _titles(tournament, member)


def test_a_dismissed_question_comes_back_when_the_asker_writes_again(tournament, host, host_client):
    enquiry = _question(tournament)
    host_client.post(_url("todo_dismiss", tournament), {"key": QUESTIONS})
    service.add_note(enquiry, host, "Ask the venue.")
    assert _volunteer_items(tournament, host)[QUESTIONS].dismissed

    service.add_inbound(enquiry, from_email=enquiry.from_email, body="Any news?")

    assert not _volunteer_items(tournament, host)[QUESTIONS].dismissed


def test_a_rejection_notice_is_a_to_do_until_it_is_sent(tournament, host, host_client):
    rescue = make_caller("rescue.committee", tournament)
    vetoed = make_applicant(tournament=tournament)
    _decide(host_client, tournament, vetoed, "decline")

    assert _titles(tournament, host)[NOTICES] == "1 rejection notice not sent"
    assert NOTICES not in _titles(tournament, rescue)  # not an approver of a soccer referee

    host_client.post(
        _url("application_rejection", tournament, pk=vetoed.pk),
        {"action": "send", "subject": "Sorry", "body": "<p>No</p>"},
    )

    assert NOTICES not in _titles(tournament, host)


def test_the_volunteers_filter_keeps_only_volunteer_items(tournament, host_client):
    LeagueFactory(tournament=tournament)  # a league without teams: a to-do of its own
    make_applicant(tournament=tournament)
    url = _url("dashboard", tournament)

    def keys(response):
        return {
            row.item.key
            for group in response.context["todo_groups"]
            for _, _, rows in group["panel"].groups
            for row in rows
        }

    everything = keys(host_client.get(url))
    assert APPLICATIONS in everything
    assert any(not key.startswith("volunteers:") for key in everything)
    assert keys(host_client.get(url, {"todo": "volunteers"})) == {APPLICATIONS}
