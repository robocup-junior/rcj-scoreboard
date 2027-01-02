"""The to-do about stored mail that could not be sent: one line for every e-mail of the tournament
that ended in ``error`` (a team's, a referee's, a volunteer's: the Outgoing mails page lists them
all), for whoever sees those e-mails there (``core.mail.scope.visible_emails``): the organizers,
and a committee for the mail of its sports.

Only ``error`` counts. ``dropped`` is a mail someone stopped, or one that archiving deleted
before it went out (``core.notifications.outbox``); neither is a failure. Each viewer dismisses
the line for themselves, as a committee sees other mail than the organizers; it comes back when
another e-mail fails, as it covers how many have failed, settled or not. A failure stays on the
page until the mail is sent again from the page that sent it (Cvent registration, visa letters,
rejection notices) or the line is dismissed. Lost mail that left the site is out of its reach.

A Cvent registration, visa letter or rejection e-mail that failed no longer counts once a later
one of the same purpose to the same volunteer went out: that is "Send again" on the Cvent and visa
letter pages, which read only the last such e-mail, and sending a rejection notice that stayed
open (``core.people.rejection_notice``). Other mail has no "Send again" and may send several
e-mails of one purpose at once, so its failures count until the line is dismissed. A failed
follow confirmation is left out: it went to an address someone typed into the public form.
"""

from __future__ import annotations

from django.db.models import Count, Exists, Max, OuterRef, Q
from django.urls import reverse

from core.mail.models import MailTemplate, OutboundEmail
from core.mail.scope import visible_emails
from core.roles import Cap
from core.setup.todo import PHASE_SETUP, TodoContext, TodoItem
from core.setup.todo_rules import MESSAGES, TodoKind

STEP = "mail_failed"
KINDS = (
    TodoKind(STEP, "An e-mail could not be sent", MESSAGES, help="As soon as an e-mail fails."),
)


def items(ctx: TodoContext) -> list[TodoItem]:
    """At most one item: how many e-mails the viewer sees on Outgoing mails could not be sent."""
    if ctx.user is None or ctx.staff is None or Cap.MAIL_SEND not in ctx.staff.caps():
        return []  # the Outgoing mails page's gate
    if not ctx.rules.on(STEP):
        return []
    open_ = Q(settled=False)
    found = (
        failures(visible_emails(ctx.tournament, ctx.staff))
        # Every failure, settled or not: a dismissed line comes back when another e-mail fails,
        # also an older queued one, and not when one is sent again.
        .aggregate(
            count=Count("pk", filter=open_),
            ever=Count("pk"),
            at=Max("created_at", filter=open_),
        )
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
                "Send a Cvent, visa letter or rejection e-mail again from its page, and dismiss "
                "this when the rest is handled."
            ),
            # ``earlier=1``: the page shows only today's mail without it.
            url=f"{page}?status={OutboundEmail.Status.ERROR}&earlier=1",
            cap=None,
            required=True,
            due=found["at"],
            done=False,
            covers=(f"mail:failed:u{ctx.user.pk}:{found['ever']}",),
            own_dismissal=True,
        )
    ]


#: The purposes a page sends again, so a later e-mail that went out replaces a failed one.
RESENT = (
    MailTemplate.Purpose.CVENT_REGISTERED,
    MailTemplate.Purpose.VISA_LETTER,
    MailTemplate.Purpose.REJECTED,
)
#: A later e-mail that reached the server; one still queued may fail too.
WENT_OUT = (OutboundEmail.Status.SENT, OutboundEmail.Status.OPENED, OutboundEmail.Status.CLICKED)


def failures(emails):
    """The e-mails of ``emails`` that ended in ``error``, each with ``settled``: an e-mail of a
    :data:`RESENT` purpose that a later one of the same purpose to the same volunteer replaced,
    and that went out (the module docstring). A follow confirmation goes to an address
    someone typed into the public form, so its failure is nobody's to-do."""
    Kind, Status = OutboundEmail.Kind, OutboundEmail.Status
    resent = Q()
    for purpose in RESENT:
        resent |= Q(types__has_tag=purpose)
    # The same types as the failure, so the failure is of that purpose too.
    again = OutboundEmail.objects.filter(
        resent,
        kind=Kind.VOLUNTEER,
        status__in=WENT_OUT,
        tournament=OuterRef("tournament"),
        person=OuterRef("person"),
        types=OuterRef("types"),
        pk__gt=OuterRef("pk"),
    )
    return (
        emails.filter(status=Status.ERROR)
        .exclude(kind=Kind.FOLLOW_CONFIRM)
        .annotate(settled=Exists(again))
    )
