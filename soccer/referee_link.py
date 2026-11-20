"""Link referees to their login account by the email a host typed on the referee form."""

from auditlog.models import LogEntry
from django.db import IntegrityError, transaction

from core.default_roles import HOST_ADDED, grant_default_roles, roles_for_keys
from soccer.models import Referee
from soccer.past_events import fill_if_blank


def link_referees(user, request=None) -> int:
    """Link every unlinked referee whose ``login_email`` is ``user``'s email; returns how many.

    Called when the person logs in (the magic link proves they own the address). A
    tournament that already has a referee on this account keeps that one.

    A new link counts as host-added (#413). Explicit ``Referee.login_roles`` choices were
    validated when saved and are granted as configured. Without a stored choice, only the
    known creator's current non-committee defaults apply. Without that actor, only the account
    is linked. One automatic mail is sent when ``request`` is given; archives get no grants.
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
        actor = None
        if referee.login_roles is None:
            created = (
                LogEntry.objects.get_for_object(referee)
                .filter(action=LogEntry.Action.CREATE)
                .select_related("actor")
                .first()
            )
            if created is None or created.actor is None:
                continue
            actor = created.actor
        grant_default_roles(
            request,
            referee.tournament,
            user,
            actor=actor,
            added_by=HOST_ADDED,
            reason="referee sign-in link",
            roles=(
                None
                if referee.login_roles is None
                else roles_for_keys(referee.tournament, referee.login_roles)
            ),
            skip_committee=referee.login_roles is None,
        )
    return linked
