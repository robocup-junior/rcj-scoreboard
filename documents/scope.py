"""Which leagues a caller may use a documents capability in."""

from core.models import League
from core.roles import REVIEWER_CAPS
from core.scopes import staff_snapshot


def leagues_for(user, tournament, cap, sport=None):
    """The tournament's leagues (of ``sport`` if given) where ``user`` holds ``cap``.

    Hosts and site admins hold every capability, so they get every league."""
    leagues = League.objects.filter(tournament=tournament)
    if sport:
        leagues = leagues.filter(league_type=sport)
    snapshot = staff_snapshot(user, tournament, with_reviews=cap in REVIEWER_CAPS)
    if snapshot.everything:
        return leagues
    return leagues.filter(pk__in=[lg.pk for lg in leagues if cap in snapshot.caps(lg)])
