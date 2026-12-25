"""Following a team by e-mail: a visitor asks, confirms from their mailbox, and can stop."""

import secrets

from django.utils import timezone

from core.models import OutboundEmail, TeamFollow
from core.notifications.audience import audience
from core.notifications.optin import forget_pending_for_address


def follow_of(team, email: str) -> TeamFollow | None:
    return TeamFollow.objects.filter(team=team, email__iexact=email).first()


def request(team, email: str) -> None:
    """Send ``email`` a confirmation link; nothing when it follows ``team`` already. Asking again
    clears an old confirmation: consent is given by the click, not by whoever typed the
    address."""
    follow = follow_of(team, email)
    if follow is not None and follow.active:
        return
    tournament = team.league.tournament
    if follow is None:
        follow = TeamFollow(tournament=tournament, team=team, email=email)
        event = "requested"
    else:
        follow.unsubscribed_at = follow.confirmed_at = None
        event = "requested again"
    follow.record(event)
    follow.save()
    mail = OutboundEmail.objects.create(
        tournament=tournament,
        to_email=email,
        kind=OutboundEmail.Kind.FOLLOW_CONFIRM,
        team=team,
        send_after=timezone.now(),
        subject=f"Confirm: follow {team.name}",
        payload={
            "heading": f"Follow {team.name}?",
            "lines": [
                f"Someone asked to follow {team.name} at {tournament.name} by email.",
                "If that was you, confirm below and you will get reminders and "
                "change notices about the team's schedule. If not, ignore this message.",
            ],
            "link_path": f"/notify/confirm/{follow.token}/",
            "link_label": "Confirm following",
            "why": "this address was entered on the team's public schedule page",
        },
        dedupe_key=f"fc:{follow.pk}:{secrets.token_hex(4)}",
    )
    mail.teams.add(team)


def confirm(follow: TeamFollow, event: str = "confirmed") -> None:
    """Record the consent. An address that got no messages here before starts from the schedule as
    it is now."""
    was_reachable = follow.email.lower() in audience(follow.tournament)
    follow.confirmed_at = timezone.now()
    follow.record(event)
    follow.save()
    if not was_reachable:
        forget_pending_for_address(follow.tournament_id, follow.email)


def stop(follow: TeamFollow | None, event: str = "unsubscribed") -> None:
    if follow is not None and follow.unsubscribed_at is None:
        follow.unsubscribed_at = timezone.now()
        follow.record(event)
        follow.save()
