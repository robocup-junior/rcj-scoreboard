"""The rejection notice a veto leaves (``core.people.rejection_notice``), sent by hand."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.mail.models import OutboundEmail
from core.mail.volunteer_texts import Purpose, volunteer_mail_log
from core.people.approval import plan, record
from core.people.approval_models import ApplicationDecision, Side
from core.people.rejection_notice import open_rejection_notices, send_rejection_notice
from core.tests.factories import make_applicant

A = ApplicationDecision.Action
Notice = ApplicationDecision.NoticeState


def _decide(person, action, actor):
    move = plan(
        person,
        action,
        mode=person.tournament.approval_mode,
        sides=frozenset({Side.LOCAL.value}),
        now=timezone.now(),
        hold_hours=48,
    )
    return record(person, move, actor=actor)


@pytest.mark.django_db
class TestRejectionNotice:
    SENT = {
        "action": "send",
        "subject": "About your\napplication,  ${first_name}",
        "body": "<p>Sorry ${first_name}</p><script>alert(1)</script>",
    }

    def _declined(self, tournament, host):
        person = make_applicant(tournament=tournament, first_name="<i>Max</i>")
        return person, _decide(person, A.VETO, host)

    def _url(self, person):
        return reverse(
            "tournament:application_rejection",
            kwargs={"slug": person.tournament.slug, "pk": person.pk},
        )

    def test_nothing_goes_out_until_an_approver_sends_it(self, tournament, host, host_client):
        person, decision = self._declined(tournament, host)
        assert not OutboundEmail.objects.filter(to_email=person.email).exists()
        assert list(open_rejection_notices(tournament)) == [decision]

        host_client.post(self._url(person), {**self.SENT, "notice": decision.pk})
        (mail,) = OutboundEmail.objects.filter(to_email=person.email)
        assert mail.subject == "About your application, <i>Max</i>"
        assert "<script" not in mail.html_body
        assert "<p>Sorry &lt;i&gt;Max&lt;/i&gt;</p>" in mail.html_body
        assert Purpose.REJECTED in mail.types
        decision.refresh_from_db()
        assert decision.notice_state == Notice.SENT
        assert decision.notice_sent_at is not None
        assert not open_rejection_notices(tournament).exists()

        host_client.post(
            self._url(person), {**self.SENT, "notice": decision.pk}
        )  # sent already: no second mail
        assert OutboundEmail.objects.filter(to_email=person.email).count() == 1

    def test_a_skipped_notice_stays_open_and_can_still_be_sent(self, tournament, host, host_client):
        person, decision = self._declined(tournament, host)
        host_client.post(self._url(person), {"action": "skip", "notice": decision.pk})
        decision.refresh_from_db()
        assert decision.notice_state == Notice.SKIPPED
        assert not OutboundEmail.objects.filter(to_email=person.email).exists()
        assert list(open_rejection_notices(tournament)) == [decision]

        host_client.post(self._url(person), {**self.SENT, "notice": decision.pk})
        decision.refresh_from_db()
        assert decision.notice_state == Notice.SENT
        assert OutboundEmail.objects.filter(to_email=person.email).count() == 1

    def test_a_lifted_veto_cancels_the_notice(self, tournament, host):
        person, decision = self._declined(tournament, host)
        _decide(person, A.LIFT_VETO, host)
        assert send_rejection_notice(decision, "Sorry", "<p>No</p>", by=host) is False
        assert not OutboundEmail.objects.filter(to_email=person.email).exists()
        assert not open_rejection_notices(tournament).exists()

    def test_a_failed_send_leaves_the_notice_open_and_tells_the_sender(
        self, tournament, host, host_client, monkeypatch
    ):
        person, decision = self._declined(tournament, host)

        def down(backend, messages):
            raise OSError("mail server down")

        with monkeypatch.context() as broken:
            broken.setattr("django.core.mail.backends.locmem.EmailBackend.send_messages", down)
            response = host_client.post(self._url(person), {**self.SENT, "notice": decision.pk})
        decision.refresh_from_db()
        assert (decision.notice_state, decision.notice_sent_at) == (Notice.PENDING, None)
        assert list(open_rejection_notices(tournament)) == [decision]
        page = response.content.decode()
        assert "could not be sent" in page
        assert "Sorry ${first_name}" in page  # what the sender typed is still there
        # The failed mail is on record, and sending again works.
        assert [m.status for m in volunteer_mail_log(tournament)] == [OutboundEmail.Status.ERROR]

        host_client.post(self._url(person), {**self.SENT, "notice": decision.pk})
        decision.refresh_from_db()
        assert decision.notice_state == Notice.SENT
        sent = OutboundEmail.objects.filter(to_email=person.email, status=OutboundEmail.Status.SENT)
        assert sent.count() == 1
