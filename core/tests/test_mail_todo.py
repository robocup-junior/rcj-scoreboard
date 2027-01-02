"""The to-do about e-mails that could not be sent (``core.mail.todo``)."""

import pytest
from django.urls import reverse

from core.mail.models import MailTemplate, OutboundEmail
from core.scopes import staff_snapshot
from core.setup.todo import tournament_todo
from core.tests.factories import OutboundEmailFactory, PersonFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

Status = OutboundEmail.Status


def _failed_item(tournament, user):
    grouped = tournament_todo(tournament, staff=staff_snapshot(user, tournament), user=user)
    return next((i for items in grouped.values() for i in items if i.step == "mail_failed"), None)


def _mail(tournament, status, **fields):
    return OutboundEmailFactory(tournament=tournament, team=None, status=status, **fields)


def test_failed_mail_is_one_line_per_viewer_until_sent_again_or_dismissed(tournament, host, client):
    composed = {"sport": "soccer", "to_email": "coach@example.org"}
    letter = {
        "kind": OutboundEmail.Kind.VOLUNTEER,
        "types": [MailTemplate.Purpose.VISA_LETTER],
        "person": PersonFactory(tournament=tournament),
    }
    _mail(tournament, Status.ERROR, **composed)
    _mail(tournament, Status.ERROR, **letter)
    _mail(tournament, Status.SENT)
    _mail(tournament, Status.DROPPED)  # stopped by someone, or deleted by archiving
    _mail(tournament, Status.ERROR, kind=OutboundEmail.Kind.FOLLOW_CONFIRM)  # a typed address
    soccer = make_caller("soccer.committee", tournament)

    item = _failed_item(tournament, host)
    assert item.title == "2 e-mails could not be sent"
    page = reverse("tournament:mail_outgoing", kwargs={"slug": tournament.slug})
    assert item.url == f"{page}?status=error&earlier=1"
    # A committee sees the mail of its sport only, as on Outgoing mails.
    assert _failed_item(tournament, soccer).title == "1 e-mail could not be sent"
    # Another mailing to the same address names no purpose: the failure still counts.
    _mail(tournament, Status.SENT, **composed)
    assert _failed_item(tournament, soccer).title == "1 e-mail could not be sent"

    # A visa letter e-mail sent again settles the failure once it goes out, not while queued.
    again = _mail(tournament, Status.QUEUED, **letter)
    assert _failed_item(tournament, host).title == "2 e-mails could not be sent"
    OutboundEmail.objects.filter(pk=again.pk).update(status=Status.SENT)
    assert _failed_item(tournament, host).title == "1 e-mail could not be sent"
    # So does a rejection notice, whose notice stays open and is sent again.
    rejection = letter | {
        "types": [OutboundEmail.Kind.VOLUNTEER, MailTemplate.Purpose.REJECTED],
    }
    _mail(tournament, Status.ERROR, **rejection)
    _mail(tournament, Status.SENT, **rejection)
    assert _failed_item(tournament, host).title == "1 e-mail could not be sent"

    # Dismissed by the host alone. A failure settled afterwards keeps it dismissed; another
    # failure brings it back, also of an e-mail queued before the newest failure.
    queued = _mail(tournament, Status.QUEUED)
    _mail(tournament, Status.ERROR, **letter)
    client.force_login(host)
    dismiss = reverse("tournament:todo_dismiss", kwargs={"slug": tournament.slug})
    assert client.post(dismiss, {"key": "mail:failed"}).status_code == 302
    assert not _failed_item(tournament, soccer).dismissed
    _mail(tournament, Status.SENT, **letter)
    assert _failed_item(tournament, host).dismissed
    OutboundEmail.objects.filter(pk=queued.pk).update(status=Status.ERROR)
    assert not _failed_item(tournament, host).dismissed
