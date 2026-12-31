"""The to-do about stored mail that could not be sent: one line for every e-mail of the tournament
that ended in ``error`` (a team's, a referee's, a volunteer's: the Outgoing mails page lists them
all), for whoever sees those e-mails there (``core.mail.scope.visible_emails``): the organizers,
and a committee for the mail of its sports.

Only ``error`` counts. ``dropped`` is a mail someone stopped, or one that archiving deleted
before it went out (``core.notifications.outbox``); neither is a failure. Each viewer dismisses
the line for themselves, as a committee sees other mail than the organizers; it comes back when
another e-mail fails, as it covers the newest failure. A failure stays on the page until
the mail is sent again from the page that sent it (Cvent registration, visa letters) or the line
is dismissed. Lost mail that left the site is out of its reach.

A failure no longer counts once a later e-mail of the same kind and types (the same purpose) to
the same address did not fail: that is how "Send again" on the Cvent registration and visa
letter pages settles one, as those pages read only the last such e-mail.
"""

from __future__ import annotations

from django.db.models import Count, Exists, Max, OuterRef
from django.urls import reverse

from core.mail.models import OutboundEmail
from core.mail.scope import visible_emails
from core.roles import Cap
from core.setup.todo import PHASE_SETUP, TodoContext, TodoItem
from core.setup.todo_rules import TodoKind

STEP = "mail_failed"
KINDS = (TodoKind(STEP, "An e-mail could not be sent"),)


def items(ctx: TodoContext) -> list[TodoItem]:
    """At most one item: how many e-mails the viewer sees on Outgoing mails could not be sent."""
    if ctx.user is None or ctx.staff is None or Cap.MAIL_SEND not in ctx.staff.caps():
        return []  # the Outgoing mails page's gate
    if not ctx.rules.on(STEP):
        return []
    found = failed(visible_emails(ctx.tournament, ctx.staff)).aggregate(
        count=Count("pk"), newest=Max("pk"), at=Max("created_at")
    )
    count = found["count"]
    if not count:
        return []
    page = reverse("tournament:mail_outgoing", kwargs={"slug": ctx.tournament.slug})
    mails = "e-mail" if count == 1 else "e-mails"
    return [
        ctx.item(
            key="mail:failed",
            league=None,
            stage=None,
            phase=PHASE_SETUP,
            step=STEP,
            title=f"{count} {mails} could not be sent",
            hint=(
                "Outgoing mails says why each failed; this counts those not sent again since. "
                "Send a Cvent or visa letter e-mail again from its page, and dismiss this when "
                "the rest is handled."
            ),
            url=f"{page}?status={OutboundEmail.Status.ERROR}",
            cap=None,
            required=True,
            due=found["at"],
            done=False,
            covers=(f"mail:failed:u{ctx.user.pk}:{found['newest']}",),
            own_dismissal=True,
        )
    ]


def failed(emails):
    """The e-mails of ``emails`` that ended in ``error`` and were not sent again since."""
    error, dropped = OutboundEmail.Status.ERROR, OutboundEmail.Status.DROPPED
    again = OutboundEmail.objects.filter(
        tournament=OuterRef("tournament"),
        to_email=OuterRef("to_email"),
        kind=OuterRef("kind"),
        types=OuterRef("types"),
        pk__gt=OuterRef("pk"),
    ).exclude(status__in=(error, dropped))
    return emails.filter(status=error).exclude(Exists(again))
