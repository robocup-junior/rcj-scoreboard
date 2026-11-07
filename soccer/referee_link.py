"""Link referees to their login account by the email a host typed on the referee form."""

from django.db import IntegrityError, transaction

from core.default_roles import HOST_ADDED, grant_default_roles
from soccer.models import Referee
from soccer.past_events import fill_if_blank


def link_referees(user, request=None) -> int:
    """Link every unlinked referee whose ``login_email`` is ``user``'s email; returns how many.

    Called when the person logs in (the magic link proves they own the address). A
    tournament that already has a referee on this account keeps that one.

    The host typed the referee, so a new link counts as host-added (#413): the person gets
    the tournament's default roles, never a committee role and never host (whoever typed the
    address may not hold the right to hand those out), and one mail when ``request`` is given. Nothing is granted in an archived tournament.
    """
    email = (user.email or "").strip()
    if not email:
        return 0
    linked = 0
    pending = Referee.objects.select_related("tournament").filter(
        user__isnull=True, login_email__iexact=email
    )
    for referee in pending.order_by("pk"):
        taken = Referee.objects.filter(tournament_id=referee.tournament_id, user=user).exists()
        if taken:
            continue
        try:
            with transaction.atomic():
                referee.user = user
                referee.save(update_fields=["user"])
        except IntegrityError:  # a concurrent login linked another row first
            continue
        linked += 1
        fill_if_blank(referee)  # a blank only; a number a host entered is asked about
        grant_default_roles(
            request,
            referee.tournament,
            user,
            added_by=HOST_ADDED,
            reason="referee sign-in link",
            skip_committee=True,
        )
    return linked
