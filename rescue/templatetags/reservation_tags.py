"""Template helper for the team portal home's Reservation card grid.

Mirrors ``rescue/templatetags/survey_tags.py`` exactly -- see that
module's docstring for why this lives as a template filter rather than
inline template ORM traversal (Django templates can only call zero-arg
callables via dot lookup) or a change to
``rescue.portal.TeamPortalHomeView``'s context (out of scope, every other
self-service card relies on that context staying fixed).
``targeted_reservations`` centralises "which reservations does this team
see, and in what state" so ``_portal_reservation_card.html`` stays a dumb
render loop.
"""

from django import template
from django.urls import reverse
from django.utils import timezone

from rescue.portal import get_or_create_team_profile
from rescue.reservations import RescueReservation, RescueReservationBooking

register = template.Library()


@register.filter(name="targeted_reservations")
def targeted_reservations(team, portal_token=None):
    """Every enabled ``RescueReservation`` visible to ``team`` (leagues/
    teams targeting -- deliberately NO "both empty means everyone"
    fallback, unlike Survey; see
    ``rescue.reservations.RescueReservation.targets_team``'s docstring),
    as a list of small dicts for the card template: ``{"reservation",
    "state", "url", "booked_slot"}``.

    ``state`` is one of ``"booked"`` / ``"closed"`` / ``"open"`` -- there
    is no "not_open" state here (a reservation has no ``opens_at``, only
    a deadline).
    """
    now = timezone.now()
    candidates = RescueReservation.objects.filter(
        tournament_id=team.league.tournament_id, enabled=True
    ).order_by("deadline")
    reservations = [r for r in candidates if r.targets_team(team)]
    if not reservations:
        return []

    profile = get_or_create_team_profile(team)
    bookings = {
        b.reservation_id: b
        for b in RescueReservationBooking.objects.filter(
            team=team, reservation__in=reservations
        ).select_related("slot")
    }
    cards = []
    for reservation in reservations:
        booking = bookings.get(reservation.pk)
        if booking is not None:
            state = "booked"
        elif now > reservation.deadline:
            state = "closed"
        else:
            state = "open"
        url = reverse(
            "rescue:team_reservation",
            kwargs={
                "slug": team.league.tournament.slug,
                "team_pk": team.pk,
                "token": portal_token or profile.access_token,
                "reservation_pk": reservation.pk,
            },
        )
        cards.append(
            {
                "reservation": reservation,
                "state": state,
                "url": url,
                "booked_slot": booking.slot if booking else None,
            }
        )
    return cards
