"""Who sees which enquiry.

- Organizers see every enquiry.
- A volunteer's question (asked signed in) goes to everyone who manages volunteers, whatever it
  is about and whichever league it is filed under.
- Any other enquiry about a league (staff put it in that category) goes to those who manage
  volunteers in that league.
- Every other enquiry goes to everyone who manages volunteers.
- A question without a tournament ("None / other" on the contact page) goes to the site admins.
"""

from django.db.models import F, Max, Q
from django.db.models.functions import Coalesce
from django.utils.translation import gettext_lazy as _

from core.enquiries.models import Enquiry, EnquiryMessage
from core.roles import Cap, Sport

#: What the settings page says about it, one line per category.
WHO_SEES = (
    (_("A volunteer's question"), _("Everyone who manages volunteers")),
    (_("League"), _("The people who manage volunteers in that league")),
    (_("Accommodation"), _("Everyone who manages volunteers")),
    (_("Registration"), _("Everyone who manages volunteers")),
    (_("Visa letter"), _("Everyone who manages volunteers")),
    (_("Something else"), _("Everyone who manages volunteers")),
)


def sees_all(staff) -> bool:
    """Organizers: every enquiry of the tournament."""
    return Cap.TOURNAMENT_SETTINGS in staff.caps()


def managed_sports(staff) -> set[str]:
    """The sports ``staff`` manages volunteers in."""
    return {
        sport.value for sport in Sport if Cap.VOLUNTEERS_MANAGE in staff.caps(None, sport.value)
    }


def _league_sports(staff, source) -> set[str]:
    """The sports whose league enquiries ``staff`` (a volunteer manager) sees: all for
    organizers and for a volunteer's question, else those they manage."""
    if sees_all(staff) or (managed_sports(staff) and source == Enquiry.Source.QUESTION):
        return {sport.value for sport in Sport}
    return managed_sports(staff)


def _hidden(sports: set[str]) -> Q:
    """The enquiries someone who manages volunteers in ``sports`` only does not see: those of
    another league that are not a volunteer's question."""
    return (
        Q(category=Enquiry.Category.LEAGUE)
        & ~Q(source=Enquiry.Source.QUESTION)
        & ~Q(sport="")
        & ~Q(sport__in=sports)
    )


def _seen(enquiries, staff):
    if sees_all(staff):
        return enquiries
    sports = managed_sports(staff)
    if not sports:
        return enquiries.none()
    return enquiries.exclude(_hidden(sports))


def visible(tournament, staff):
    """The enquiries of ``tournament`` that ``staff`` sees."""
    return _seen(Enquiry.objects.filter(tournament=tournament), staff)


def awaiting_reply(enquiries):
    """Those of ``enquiries`` that wait for an answer: the asker wrote last, and they are not
    resolved or closed."""
    return enquiries.filter(
        awaits_staff=True, status__in=(Enquiry.Status.OPEN, Enquiry.Status.IN_PROGRESS)
    )


def with_waiting_since(enquiries):
    """``enquiries`` with ``waiting_since``: when the asker last wrote, or when the enquiry was
    opened if no message of theirs is kept. The reply's due time counts from it."""
    inbound = Q(messages__kind=EnquiryMessage.Kind.INBOUND)
    return enquiries.annotate(
        waiting_since=Coalesce(Max("messages__created_at", filter=inbound), F("created_at"))
    )


def waiting_count(slug: str, staff) -> int:
    """How many enquiries of the tournament ``slug`` that ``staff`` sees wait for an answer
    (the sidebar's number)."""
    return awaiting_reply(_seen(Enquiry.objects.filter(tournament__slug=slug), staff)).count()


def without_tournament():
    """The questions sent with "None / other", for the site admins."""
    return Enquiry.objects.filter(tournament__isnull=True)


def site_waiting_count() -> int:
    """How many of them wait for an answer (the sidebar's number)."""
    return awaiting_reply(without_tournament()).count()


def assignment_scopes(enquiry) -> dict:
    """Volunteer managers and the leagues in which they can take this enquiry.

    The empty string covers non-league enquiries. As in ``_hidden``, a volunteer's own
    question remains visible to all managers even after a change of league.
    """
    from core.people.approvers import candidate_users
    from core.scopes import staff_snapshots_for

    users = candidate_users(enquiry.tournament)
    snapshots = staff_snapshots_for(users, enquiry.tournament)
    scopes = {}
    for user in users:
        staff = snapshots[user.pk]
        if Cap.VOLUNTEERS_MANAGE not in staff.caps():
            continue
        if sports := _league_sports(staff, enquiry.source):
            scopes[user] = ["", *sorted(sports)]
    return scopes
