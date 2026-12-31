"""The to-do about e-mails that could not be sent (``core.mail.todo``)."""

import pytest
from django.urls import reverse

from core.mail.models import MailTemplate, OutboundEmail
from core.scopes import staff_snapshot
from core.setup.todo import tournament_todo
from core.tests.factories import OutboundEmailFactory
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db

Status = OutboundEmail.Status


def _failed_item(tournament, user):
    grouped = tournament_todo(tournament, staff=staff_snapshot(user, tournament), user=user)
    return next((i for items in grouped.values() for i in items if i.step == "mail_failed"), None)


def _mail(tournament, status, **fields):
    return OutboundEmailFactory(tournament=tournament, team=None, status=status, **fields)


def test_failed_mail_is_one_line_per_viewer_until_sent_again_or_dismissed(tournament, host, client):
    letter = {
        "kind": OutboundEmail.Kind.VOLUNTEER,
        "types": [MailTemplate.Purpose.VISA_LETTER],
        "to_email": "ada@example.org",
    }
    _mail(tournament, Status.ERROR, **letter)
    _mail(tournament, Status.SENT)
    _mail(tournament, Status.DROPPED)  # stopped by someone, or deleted by archiving
    soccer = make_caller("soccer.committee", tournament)

    item = _failed_item(tournament, host)
    assert item.title == "1 e-mail could not be sent"
    page = reverse("tournament:mail_outgoing", kwargs={"slug": tournament.slug})
    assert item.url == f"{page}?status=error"
    # A committee sees the mail of its sport only, as on Outgoing mails.
    assert _failed_item(tournament, soccer) is None

    _mail(tournament, Status.ERROR, sport="soccer")
    assert _failed_item(tournament, host).title == "2 e-mails could not be sent"
    assert _failed_item(tournament, soccer).title == "1 e-mail could not be sent"

    # The visa letter e-mail sent again: the first failure no longer counts.
    _mail(tournament, Status.SENT, **letter)
    assert _failed_item(tournament, host).title == "1 e-mail could not be sent"

    # Dismissed by the host alone; it comes back when another e-mail fails.
    client.force_login(host)
    dismiss = reverse("tournament:todo_dismiss", kwargs={"slug": tournament.slug})
    assert client.post(dismiss, {"key": "mail:failed"}).status_code == 302
    assert _failed_item(tournament, host).dismissed
    assert not _failed_item(tournament, soccer).dismissed
    _mail(tournament, Status.ERROR)
    assert not _failed_item(tournament, host).dismissed
