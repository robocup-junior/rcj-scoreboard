"""The volunteer to-dos of the tournament's list (``core.people.todo``, Shape 9): one item for each
application, enquiry and rejection notice the viewer may act on, oldest first; a dismissal is the
viewer's own, and the dashboard's category filter keeps one category."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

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


def _key(category, obj):
    return f"volunteers:{category}:{obj.pk}"


def _volunteer_items(tournament, user):
    """``{key: item}`` of ``user``'s volunteer to-dos, in the list's order."""
    grouped = tournament_todo(tournament, staff=staff_snapshot(user, tournament), user=user)
    return {
        item.key: item
        for items in grouped.values()
        for item in items
        if item.key.startswith("volunteers:")
    }


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _decide(client, tournament, person, decision):
    url = _url("application_decide", tournament, pk=person.pk)
    return client.post(url, {"decision": decision})


def _dismiss(client, tournament, key):
    assert client.post(_url("todo_dismiss", tournament), {"key": key}).status_code == 302


def _question(tournament, **fields):
    return service.open_enquiry(
        tournament,
        **{"source": Enquiry.Source.FORM, "from_email": "ada@example.org", "body": "Parking?"}
        | fields,
    )


def _dashboard_keys(client, tournament, **query):
    """The keys of the open to-dos the dashboard shows, in their order."""
    response = client.get(_url("dashboard", tournament), query)
    return [
        row.item.key
        for group in response.context["todo_groups"]
        for _, _, rows in group["panel"].groups
        for row in rows
    ]


def test_each_application_is_an_item_for_those_who_decide_it(tournament, host):
    soccer = make_caller("soccer.committee", tournament)
    rescue = make_caller("rescue.committee", tournament)
    member = group_member(tournament, Side.LOCAL.value)
    # Two offer to referee (soccer); one wishes only a role of no sport, which organizers and
    # groups decide but no committee.
    referees = [make_applicant(tournament=tournament, last_name=n) for n in ("Byron", "King")]
    photographer = make_applicant(
        tournament=tournament,
        referee=False,
        preferred_roles=[{"role_name": "Photographer", "league": None, "rank": 1}],
    )
    make_applicant(tournament=tournament, status=Person.Status.APPROVED)  # decided already

    everyone = {_key("applications", person) for person in [*referees, photographer]}
    assert set(_volunteer_items(tournament, host)) == everyone
    assert set(_volunteer_items(tournament, member)) == everyone
    soccers = _volunteer_items(tournament, soccer)
    assert set(soccers) == {_key("applications", person) for person in referees}
    assert not _volunteer_items(tournament, rescue)  # not their sport
    assert not _volunteer_items(tournament, referees[0].user)
    item = soccers[_key("applications", referees[0])]
    assert item.title == "Application from Ada Byron waits for your decision"
    assert item.url == _url("applications", tournament) + f"#person-{referees[0].pk}"
    # An approval group member decides on the dashboard: no Volunteer applications page.
    assert all(i.url.endswith("#decide") for i in _volunteer_items(tournament, member).values())


def test_a_held_application_waits_only_for_the_side_that_confirms_it(tournament, host, host_client):
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.save(update_fields=["approval_mode"])
    committee = make_caller("soccer.committee", tournament)
    held, waiting = make_applicant(tournament=tournament), make_applicant(tournament=tournament)

    _decide(host_client, tournament, held, "approve")

    held.refresh_from_db()
    assert held.status == Person.Status.HELD
    assert set(_volunteer_items(tournament, host)) == {_key("applications", waiting)}
    items = _volunteer_items(tournament, committee)
    assert set(items) == {_key("held", held), _key("applications", waiting)}
    assert items[_key("held", held)].url == (
        _url("applications_held", tournament) + f"#person-{held.pk}"
    )


def test_items_come_oldest_first_whatever_their_category(tournament, host, host_client):
    now = timezone.now()
    vetoed = make_applicant(tournament=tournament, applied_at=now - timedelta(days=9))
    _decide(host_client, tournament, vetoed, "decline")
    notice = vetoed.application_decisions.get(notice_state="pending")
    notice.created_at = now - timedelta(days=1)
    notice.save(update_fields=["created_at"])
    newer = make_applicant(tournament=tournament, applied_at=now - timedelta(days=2))
    question = _question(tournament)
    message = question.messages.get()
    message.created_at = now - timedelta(days=3)
    message.save(update_fields=["created_at"])
    older = make_applicant(tournament=tournament, applied_at=now - timedelta(days=4))

    assert _dashboard_keys(host_client, tournament, todo="volunteers") == [
        _key("applications", older),
        _key("enquiries", question),
        _key("applications", newer),
        _key("notices", notice),
    ]


def test_a_dismissal_hides_only_that_item_and_only_from_the_viewer(tournament, host, host_client):
    soccer = make_caller("soccer.committee", tournament)
    member = group_member(tournament, Side.LOCAL.value)
    dismissed, other = make_applicant(tournament=tournament), make_applicant(tournament=tournament)

    _dismiss(host_client, tournament, _key("applications", dismissed))

    mine = _volunteer_items(tournament, host)
    assert mine[_key("applications", dismissed)].dismissed
    assert not mine[_key("applications", other)].dismissed
    assert not _volunteer_items(tournament, soccer)[_key("applications", dismissed)].dismissed
    assert not _volunteer_items(tournament, member)[_key("applications", dismissed)].dismissed


def test_enquiries_are_items_for_those_who_answer_them_while_they_wait(tournament, host):
    soccer = make_caller("soccer.committee", tournament)
    member = group_member(tournament, Side.LOCAL.value)
    league_soccer = _question(tournament, category=Enquiry.Category.LEAGUE, sport="soccer")
    league_rescue = _question(tournament, category=Enquiry.Category.LEAGUE, sport="rescue")
    general = _question(tournament, from_name="Ada Lovelace", subject="Parking")
    answered = _question(tournament)
    answered.awaits_staff = False
    answered.save(update_fields=["awaits_staff"])
    closed = _question(tournament)
    closed.status = Enquiry.Status.CLOSED
    closed.save(update_fields=["status"])

    mine = _volunteer_items(tournament, host)
    assert set(mine) == {_key("enquiries", q) for q in (league_soccer, league_rescue, general)}
    assert mine[_key("enquiries", general)].title == (
        "Question from Ada Lovelace waits for a reply: Parking"
    )
    assert mine[_key("enquiries", general)].url == _url(
        "mail_enquiry_detail", tournament, pk=general.pk
    )
    assert set(_volunteer_items(tournament, soccer)) == {
        _key("enquiries", q) for q in (league_soccer, general)
    }
    # An approval group decides applications; it does not answer the enquiries.
    assert not _volunteer_items(tournament, member)


def test_a_dismissed_enquiry_comes_back_when_the_asker_writes_again(tournament, host, host_client):
    enquiry = _question(tournament)
    _dismiss(host_client, tournament, _key("enquiries", enquiry))
    service.add_note(enquiry, host, "Ask the venue.")
    assert _volunteer_items(tournament, host)[_key("enquiries", enquiry)].dismissed

    service.add_inbound(enquiry, from_email=enquiry.from_email, body="Any news?")

    assert not _volunteer_items(tournament, host)[_key("enquiries", enquiry)].dismissed


def test_a_rejection_notice_is_a_to_do_until_it_is_sent(tournament, host, host_client):
    rescue = make_caller("rescue.committee", tournament)
    vetoed = make_applicant(tournament=tournament, first_name="Bob", last_name="Smith")
    _decide(host_client, tournament, vetoed, "decline")
    notice = vetoed.application_decisions.get(notice_state="pending")

    item = _volunteer_items(tournament, host)[_key("notices", notice)]
    assert item.title == "Rejection notice to Bob Smith not sent"
    assert item.url == _url("application_rejection", tournament, pk=vetoed.pk)
    assert not _volunteer_items(tournament, rescue)  # not an approver of a soccer referee

    host_client.post(
        _url("application_rejection", tournament, pk=vetoed.pk),
        {"action": "send", "subject": "Sorry", "body": "<p>No</p>"},
    )

    assert not _volunteer_items(tournament, host)


def test_the_category_filter_keeps_only_that_category(tournament, host_client):
    LeagueFactory(tournament=tournament)  # a league without teams: a to-do of its own
    applicant = make_applicant(tournament=tournament)
    enquiry = _question(tournament)
    application, question = _key("applications", applicant), _key("enquiries", enquiry)

    everything = _dashboard_keys(host_client, tournament)
    assert {application, question} <= set(everything)
    assert any(not key.startswith("volunteers:") for key in everything)
    assert _dashboard_keys(host_client, tournament, todo="volunteers") == [application, question]
    assert _dashboard_keys(host_client, tournament, todo="applications") == [application]
    assert _dashboard_keys(host_client, tournament, todo="enquiries") == [question]
    assert _dashboard_keys(host_client, tournament, todo="nonsense") == everything
