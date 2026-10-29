"""Link referees to their login account by the email a host typed on the referee form."""

from django.db import IntegrityError, transaction

from soccer.models import Referee


def link_referees(user) -> int:
    """Link every unlinked referee whose ``login_email`` is ``user``'s email; returns how many.

    Called when the person logs in (the magic link proves they own the address). A
    tournament that already has a referee on this account keeps that one.
    """
    email = (user.email or "").strip()
    if not email:
        return 0
    linked = 0
    pending = Referee.objects.filter(user__isnull=True, login_email__iexact=email)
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
    return linked
