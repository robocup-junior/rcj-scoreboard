"""PostgreSQL races in the volunteer application flow (#686).

A decision waits on the tournament lock while an organizer changes who may decide: the decide
view checks the decider before it takes the lock, so it must work out who the decider is again
once it holds the lock. A rejection e-mail goes out under the notice's row lock while an
approver lifts the veto or another approver sends it."""

import pytest
from django.contrib.messages import get_messages
from django.db import connection
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.mail.models import OutboundEmail
from core.mail.volunteer_texts import send_rejection_notice
from core.models import Tournament
from core.people.approval import plan, record
from core.people.approval_models import ApplicationDecision, ApprovalGroupMember, Side
from core.teams.contact_retention import archive_tournament
from core.tests.factories import group_member, make_applicant
from tests.helpers import decide_data, make_caller, race, race_writes

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores row locks."),
]


@pytest.mark.sweep
def test_a_peer_whose_peer_approval_is_switched_off_while_she_waits_decides_nothing(tournament):
    tournament.volunteers_may_decide_requests = True
    tournament.save(update_fields=["volunteers_may_decide_requests"])
    peer = Client()
    peer.force_login(make_caller("soccer.inspector", tournament))
    person = make_applicant(tournament=tournament)
    url = reverse(
        "tournament:application_decide", kwargs={"slug": tournament.slug, "pk": person.pk}
    )
    body = decide_data(person, "approve")

    def switch_peers_off():
        locked = Tournament.objects.get(pk=tournament.pk)  # this thread holds its lock
        locked.volunteers_may_decide_requests = False
        locked.save(update_fields=["volunteers_may_decide_requests", "updated_at"])

    response = race(
        tournament, lambda: peer.post(url, body), archive=False, while_blocked=switch_peers_off
    )
    said = " ".join(str(message) for message in get_messages(response.wsgi_request))
    assert "What you may do with the application from" in said
    person.refresh_from_db()
    assert person.status == "applied"
    assert not person.application_decisions.exists()


def _said(response):
    return " ".join(str(message) for message in get_messages(response.wsgi_request))


def _vetoed(tournament, host):
    """A declined applicant and the veto whose rejection e-mail waits to be sent."""
    person = make_applicant(tournament=tournament)
    move = plan(
        person,
        ApplicationDecision.Action.VETO,
        mode=tournament.approval_mode,
        sides=frozenset({Side.LOCAL.value}),
        now=timezone.now(),
        hold_hours=48,
    )
    return person, record(person, move, actor=host)


@pytest.mark.sweep
@pytest.mark.parametrize("action", ["send", "skip"])
def test_removed_approver_cannot_handle_a_rejection(tournament, action):
    person, veto = _vetoed(tournament, make_caller("host", tournament))
    user = group_member(tournament, Side.LOCAL)
    client = Client()
    client.force_login(user)
    url = reverse(
        "tournament:application_rejection", kwargs={"slug": tournament.slug, "pk": person.pk}
    )
    body = {"action": action, "subject": "Sorry", "body": "<p>No</p>", "notice": veto.pk}
    race(
        tournament,
        lambda: client.post(url, body),
        archive=False,
        while_blocked=lambda: ApprovalGroupMember.objects.filter(user=user).delete(),
    )
    veto.refresh_from_db()
    assert veto.notice_state == ApplicationDecision.NoticeState.PENDING
    assert not OutboundEmail.objects.filter(to_email=person.email).exists()


def test_archive_wins_before_rejection_delivery(tournament):
    host = make_caller("host", tournament)
    person, veto = _vetoed(tournament, host)
    sent = race_writes(
        lambda: archive_tournament(tournament.pk),
        lambda: send_rejection_notice(veto, "Sorry", "<p>No</p>", by=host),
    )
    assert not sent
    veto.refresh_from_db()
    assert veto.notice_state == ApplicationDecision.NoticeState.PENDING
    assert not OutboundEmail.objects.filter(to_email=person.email).exists()


@pytest.mark.sweep
def test_a_veto_lifted_while_its_rejection_e_mail_goes_out_leaves_the_e_mail_sent(tournament):
    host = make_caller("host", tournament)
    person, veto = _vetoed(tournament, host)
    lifter = Client()
    lifter.force_login(make_caller("host", tournament))
    url = reverse(
        "tournament:application_decide", kwargs={"slug": tournament.slug, "pk": person.pk}
    )
    body = decide_data(person, "lift")

    race_writes(
        lambda: send_rejection_notice(veto, "Sorry", "<p>No</p>", by=host),
        lambda: lifter.post(url, body),
    )
    person.refresh_from_db()
    assert person.status == "applied"
    veto.refresh_from_db()
    assert veto.notice_state == ApplicationDecision.NoticeState.SENT
    assert OutboundEmail.objects.filter(to_email=person.email).count() == 1


def test_a_rejection_e_mail_another_approver_sends_first_goes_out_once_and_says_so(tournament):
    host = make_caller("host", tournament)
    person, veto = _vetoed(tournament, host)
    other = Client()
    other.force_login(make_caller("host", tournament))
    url = reverse(
        "tournament:application_rejection", kwargs={"slug": tournament.slug, "pk": person.pk}
    )
    body = {"action": "send", "subject": "Sorry", "body": "<p>No</p>", "notice": veto.pk}

    response = race_writes(
        lambda: send_rejection_notice(veto, "Sorry", "<p>No</p>", by=host),
        lambda: other.post(url, body),
    )
    assert "was not sent: it went out already, or the veto was lifted" in _said(response)
    assert OutboundEmail.objects.filter(to_email=person.email).count() == 1
