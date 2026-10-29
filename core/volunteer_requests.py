"""Who may decide a volunteer request, and which requests a person may decide (#221, #354).

Hosts decide any request. A committee member decides requests for leagues of their own sport
(``Cap.VOLUNTEERS_MANAGE`` in the league), or a request that names no league. If the tournament
allows it (``volunteers_may_decide_requests``, on by default), any other volunteer of the
tournament, one linked to a login account, may decide too. Nobody decides their own request.
"""

from core.models import VolunteerRequest
from core.roles import Cap, Sport

HOST_OR_COMMITTEE = "host_or_committee"
PEER = "peer"


def decider_kind(user, tournament, staff, volunteer_request) -> str | None:
    """``HOST_OR_COMMITTEE``, ``PEER`` or ``None``: how ``user`` may decide ``volunteer_request``."""
    if not user.is_authenticated or user.pk == volunteer_request.user_id:
        return None
    if Cap.TOURNAMENT_SETTINGS in staff.caps():
        return HOST_OR_COMMITTEE
    leagues = list(volunteer_request.leagues.all())
    if leagues:
        committee = any(Cap.VOLUNTEERS_MANAGE in staff.caps(league) for league in leagues)
    else:
        committee = any(Cap.VOLUNTEERS_MANAGE in staff.caps(None, sport) for sport in Sport)
    if committee:
        return HOST_OR_COMMITTEE
    if (
        tournament.volunteers_may_decide_requests
        and tournament.volunteers.filter(user=user).exists()
    ):
        return PEER
    return None


def decidable_requests(user, tournament, staff) -> list[VolunteerRequest]:
    """The tournament's pending requests ``user`` may decide, oldest first."""
    pending = (
        tournament.volunteer_requests.filter(status=VolunteerRequest.Status.PENDING)
        .select_related("user")
        .prefetch_related("leagues")
        .order_by("created_at", "id")
    )
    return [r for r in pending if decider_kind(user, tournament, staff, r)]
