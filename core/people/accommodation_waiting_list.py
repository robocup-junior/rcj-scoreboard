"""The waiting list for a bed: putting a request there. What the list means for the beds, and how
a request leaves it, is in ``core.people.accommodation``."""

from django.db import transaction
from django.utils.translation import gettext as _

from core.mail.models import MailTemplate
from core.mail.volunteer_texts import send_now
from core.people.accommodation import Refused, State, bed_mail, decide
from core.people.accommodation_models import AccommodationRequest

#: What can go on the waiting list: a request nobody decided, or that one side confirmed.
LISTABLE = (State.ASKED, State.CONFIRMED_INTERNATIONAL, State.CONFIRMED_LOCAL)


def waitlist(request, *, side, by) -> bool:
    """Put ``request`` on the waiting list for a bed and tell the volunteer: it holds no bed.
    Returns whether the e-mail went out. Raises :class:`Refused` once it is decided otherwise,
    also by someone else meanwhile."""
    with transaction.atomic():
        request = AccommodationRequest.objects.select_for_update().get(pk=request.pk)
        if request.state not in LISTABLE:
            raise Refused(
                _("This request cannot go on the waiting list. Its state is: %(state)s.")
                % {"state": request.get_state_display()}
            )
        decide(request, State.WAITLISTED, side=side, by=by)
    return send_now(bed_mail(request, MailTemplate.Purpose.BED_WAITLISTED))
