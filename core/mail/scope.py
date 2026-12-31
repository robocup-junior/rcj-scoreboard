"""Which stored mail of a tournament a caller sees: hosts all of it; anyone else the mail of the
sports in which they hold ``mail.send``, plus referee notifications when they manage soccer
referees. The mail pages (``core.mail.views._MailScopeMixin``) and the failed-mail to-do
(``core.mail.todo``) read through these functions, so they show the same mail."""

from django.db.models import Q

from core.mail.models import OutboundEmail
from core.models import League
from core.roles import Cap, Sport


def mail_sports(staff) -> list[str]:
    """Sports (``League.Type`` values) in which ``staff`` holds ``mail.send``."""
    return [sport for sport in League.Type.values if Cap.MAIL_SEND in staff.caps(sport=sport)]


def sees_referees(staff) -> bool:
    """Referee notifications are read by those who manage soccer referees."""
    return staff.everything or Cap.REFEREES_MANAGE in staff.caps(None, Sport.SOCCER)


def visible_emails(tournament, staff):
    """The stored mail of ``tournament`` that ``staff`` sees. A follow confirmation is shown to
    hosts only."""
    emails = OutboundEmail.objects.filter(tournament=tournament)
    if staff.everything:
        return emails
    sports = mail_sports(staff)
    recipient = Q(pk__in=[])
    for sport in sports:
        recipient |= Q(**{f"payload__recipient_sports__{sport}": True})
    if sees_referees(staff):
        recipient |= Q(for_referee=True)
    notification = (
        Q(kind__in=OutboundEmail.NOTIFICATION_KINDS)
        & ~Q(kind=OutboundEmail.Kind.FOLLOW_CONFIRM)
        & recipient
    )
    ordinary = ~Q(kind__in=OutboundEmail.NOTIFICATION_KINDS) & Q(sport__in=sports)
    return emails.filter(ordinary | notification)
