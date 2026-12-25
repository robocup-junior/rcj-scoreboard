"""The rows of Outgoing mails that are still to come, and what a person can do to one: send it
now, or not at all.

:data:`KINDS` has a class for each prefix of a row's key (``core.notifications.upcoming``). Its
``find(scope, ident)`` gives the row, or None when it is not the caller's or not waiting any more;
``scope`` is the page's view, which knows what the caller may see. ``effects`` says what each
action changes, and ``send_now(user)`` and ``dont_send(user)`` do it, with an audit entry, and
return the message to show, ``(level, text)``.
"""

import datetime

from auditlog.models import LogEntry
from django.contrib import messages
from django.db import transaction
from django.utils import timezone

from core.activity.audit import log_change
from core.ids import parse_pk
from core.mail.models import Mailing, OutboundEmail
from core.models import NotificationSettings, NotifiedItemState, Team
from core.notifications.audience import audience
from core.notifications.message import fmt_when
from core.notifications.outbox import expand
from core.notifications.planner import plan_tournament
from core.text import counted

Status = OutboundEmail.Status

QUEUED = messages.SUCCESS, "Queued to go out on the next pass (within a minute)."
CHANGED = messages.ERROR, "That message changed meanwhile; nothing was changed."


class StoredMail:
    """A mail that is queued."""

    dont_label = "Don't send"

    def __init__(self, mail):
        self.mail, self.subject = mail, mail.subject

    @classmethod
    def find(cls, scope, ident):
        mail = scope.mail_emails().filter(pk=parse_pk(ident), status=Status.QUEUED).first()
        return mail and cls(mail)

    def effects(self, tz) -> dict[str, str]:
        what = f"'{self.subject}' to {self.mail.to_email}"
        when = fmt_when(self.mail.send_after or self.mail.created_at, tz)
        return {
            "send_now": f"{what} is sent now instead of {when}.",
            "dont_send": f"{what} is not sent, and stays in the list as not sent.",
        }

    def send_now(self, user):
        reason = f"Sent now by {user.email}"
        return QUEUED if self._update(user, send_after=timezone.now(), reason=reason) else CHANGED

    def dont_send(self, user):
        reason = f"Dropped by {user.email}."
        if not self._update(user, status=Status.DROPPED, reason=reason):
            return CHANGED
        return messages.SUCCESS, "Dropped: it will not be sent."

    def _update(self, user, **new) -> bool:
        """Write ``new`` to the mail; False when it is not queued any more."""
        mail = self.mail
        # By hand: the send log is audit-scoped but not auditlog-registered.
        changes = {name: [str(getattr(mail, name)), str(value)] for name, value in new.items()}
        with transaction.atomic():
            if not OutboundEmail.objects.filter(pk=mail.pk, status=Status.QUEUED).update(**new):
                return False
            for name, value in new.items():
                setattr(mail, name, value)
            log_change(mail, actor=user, changes=changes)
        return True


class ScheduledMailing:
    """A composed mail with a time set."""

    dont_label = "Hold back"

    def __init__(self, mailing):
        self.mailing, self.subject = mailing, mailing.subject

    @classmethod
    def find(cls, scope, ident):
        mailing = scope.scoped_mailings(
            Mailing.objects.filter(
                pk=parse_pk(ident), tournament=scope.tournament, status=Mailing.Status.SCHEDULED
            )
        ).first()
        return mailing and cls(mailing)

    def effects(self, tz) -> dict[str, str]:
        when = fmt_when(self.mailing.send_at, tz)
        return {
            "send_now": f"'{self.subject}' is sent now instead of {when}: its recipients are "
            "worked out now.",
            "dont_send": f"'{self.subject}' goes to Drafts and is not sent {when}.",
        }

    def send_now(self, user):
        created = expand(self.mailing, timezone.now())
        if created == 0:
            return (
                messages.WARNING,
                "Nothing was queued: nobody is left to send this message to.",
            )
        return QUEUED if created else CHANGED

    def dont_send(self, user):
        if not self.mailing.hold(actor=user):
            return CHANGED
        return messages.SUCCESS, "Held back: it is in Drafts."


class HeldChanges:
    """The schedule changes collected for one address until its batching window ends."""

    dont_label = "Don't send"

    def __init__(self, tournament, email, states):
        self.tournament, self.email, self.states = tournament, email, states
        self.subject = f"Schedule changes for {tournament.name}"

    @classmethod
    def find(cls, scope, ident):
        email = ident.strip().lower()
        if not scope.staff.everything:
            recipient = audience(scope.tournament).get(email)
            if recipient is None:
                return None
            contact = scope.mail_teams().filter(pk__in=recipient.team_ids).exists()
            if not contact and not (recipient.referee_ids and scope.sees_referees()):
                return None
        states = list(
            NotifiedItemState.objects.filter(
                tournament=scope.tournament,
                email=email,
                channel="email",
                pending_since__isnull=False,
            )
        )
        return cls(scope.tournament, email, states) if states else None

    def effects(self, tz) -> dict[str, str]:
        titles = ", ".join(sorted({state.title for state in self.states}))
        return {
            "send_now": f"The collected changes ({titles}) go to {self.email} now instead of when "
            "the batching window ends.",
            "dont_send": f"{self.email} is never told about these changes ({titles}); later "
            "changes are still sent.",
        }

    def send_now(self, user):
        now = timezone.now()
        conf = NotificationSettings.objects.get(tournament=self.tournament)
        window = datetime.timedelta(minutes=conf.batch_minutes + 1)
        NotifiedItemState.objects.filter(pk__in=[state.pk for state in self.states]).update(
            pending_since=now - window
        )
        plans = plan_tournament(self.tournament, now, only_email=self.email)
        said = [
            StoredMail(notice).send_now(user)
            for plan in plans
            for notice in plan.deliveries
            if notice.pk is not None and OutboundEmail.Kind.CHANGE in notice.types
        ]
        if QUEUED in said:
            return QUEUED
        if held := next((plan.held for plan in plans if plan.held), ""):
            return messages.WARNING, f"The changes are not queued: {held}."
        return CHANGED

    def dont_send(self, user):
        """The record is a dropped row, so it shows in the list and the audit trail."""
        count = len(self.states)
        recipient = audience(self.tournament).get(self.email)
        contact_of = recipient.team_ids if recipient else ()
        teams = list(
            Team.objects.filter(pk__in=recipient.all_team_ids if recipient else ()).select_related(
                "league"
            )
        )
        for_referee = bool(recipient and recipient.referee_ids)
        sport, team_name = OutboundEmail.sport_and_name(teams, for_referee=for_referee)
        with transaction.atomic():
            row = OutboundEmail.objects.create(
                tournament=self.tournament,
                to_email=self.email,
                kind=OutboundEmail.Kind.CHANGE,
                subject=f"{self.subject} ({counted(count, 'item')})",
                status=Status.DROPPED,
                reason=f"Dropped by {user.email}.",
                team=teams[0] if len(teams) == 1 else None,
                sport=sport,
                team_name=team_name,
                for_referee=for_referee,
                payload={
                    "lines": [state.title for state in self.states],
                    "recipient_sports": {
                        team.league.league_type: True for team in teams if team.pk in contact_of
                    },
                    "follow_origin": bool(recipient and recipient.follow_team_ids),
                },
            )
            row.teams.set(teams)
            for state in self.states:
                if state.current_fp is None:
                    state.delete()
                else:
                    NotifiedItemState.objects.filter(pk=state.pk).update(
                        notified_fp=state.current_fp, pending_since=None
                    )
            log_change(
                row,
                action=LogEntry.Action.CREATE,
                actor=user,
                changes={"status": ["None", Status.DROPPED], "to_email": ["None", self.email]},
            )
        return messages.SUCCESS, "Dropped: they will not be told about these changes."


KINDS = {"mail": StoredMail, "mailing": ScheduledMailing, "held": HeldChanges}
