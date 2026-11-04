"""Who may decide a volunteer request, and which requests a person may decide (#221, #354).

Hosts decide any request. A committee member decides requests for leagues of their own sport
(``Cap.VOLUNTEERS_MANAGE`` in the league), or a request that names no league. If the tournament
allows it (``volunteers_may_decide_requests``, on by default), any other volunteer of the
tournament, one linked to a login account, may decide too, and likewise every referee of the
tournament when ``referees_may_decide_requests`` (on by default, Q11) is on. Nobody decides their own request.
"""

from core.default_roles import HOST_ADDED, SELF_ADDED, assignable_keys, role_ticks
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
    # What the person offers to referee counts too: a request ticking only "can referee" has an
    # empty ``leagues`` but still names leagues.
    leagues = [*volunteer_request.leagues.all(), *volunteer_request.can_leagues.all()]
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
    if tournament.referees_may_decide_requests and tournament.referees.filter(user=user).exists():
        return PEER
    return None


def decidable_requests(user, tournament, staff) -> list[VolunteerRequest]:
    """The tournament's pending requests ``user`` may decide, oldest first."""
    pending = (
        tournament.volunteer_requests.filter(status=VolunteerRequest.Status.PENDING)
        .select_related("user", "join_link")
        .prefetch_related("leagues", "can_leagues")
        .order_by("created_at", "id")
    )
    kinds = {r.pk: decider_kind(user, tournament, staff, r) for r in pending}
    return add_role_ticks(user, tournament, staff, [r for r in pending if kinds[r.pk]], kinds=kinds)


def add_role_ticks(user, tournament, staff, requests, *, kinds=None) -> list[VolunteerRequest]:
    """Give each request ``role_ticks`` (U007) and ``role_idp``: the roles ``user`` may hand out.

    Pre-ticked: the tournament's default roles that ``user`` may give; a peer approver gets
    none pre-ticked when the tournament switched the default off for peer additions.
    """
    allowed = assignable_keys(user, tournament)
    for req in requests:
        kind = kinds[req.pk] if kinds else decider_kind(user, tournament, staff, req)
        req.role_ticks = role_ticks(
            tournament,
            user,
            # A request that came through a join link starts from that link's roles (R16).
            ticked=req.join_link.role_keys if req.join_link_id else None,
            added_by=SELF_ADDED if kind == PEER else HOST_ADDED,
            allowed=allowed,
        )
        req.role_idp = f"request-{req.pk}-role"
    return list(requests)
