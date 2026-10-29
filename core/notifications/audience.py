"""Who can be notified: addresses with an active opt-in that are still a contact or referee.

An opt-in whose address is no longer a team contact or an active referee's login does
nothing (a removed contact or a deactivated referee stops getting mail on the next pass).
"""

from dataclasses import dataclass, field

from core.models import NotificationOptIn, TeamContact


@dataclass
class Audience:
    email: str
    optin: NotificationOptIn
    team_ids: set[int] = field(default_factory=set)
    referee_ids: set[int] = field(default_factory=set)

    @property
    def reachable(self) -> bool:
        return bool(self.team_ids or self.referee_ids)


def audience(tournament) -> dict[str, Audience]:
    """``{lower-cased email: Audience}`` for active email opt-ins with a role here."""
    from soccer.models import Referee

    optins = {
        o.email.lower(): o
        for o in NotificationOptIn.objects.filter(
            tournament=tournament, channel="email", opted_out_at__isnull=True
        )
    }
    result = {email: Audience(email, optin) for email, optin in optins.items()}
    if not optins:
        return {}
    for team_id, email in TeamContact.objects.filter(
        team__league__tournament=tournament
    ).values_list("team_id", "email"):
        if (aud := result.get(email.lower())) is not None:
            aud.team_ids.add(team_id)
    for referee_id, email in Referee.objects.filter(
        tournament=tournament, active=True, user__isnull=False
    ).values_list("pk", "user__email"):
        if (aud := result.get((email or "").lower())) is not None:
            aud.referee_ids.add(referee_id)
    return {email: aud for email, aud in result.items() if aud.reachable}


def enable_counts(tournament) -> dict:
    """What switching notifications on will reach, for the confirm page."""
    reach = audience(tournament)
    teams = {tid for aud in reach.values() for tid in aud.team_ids}
    return {
        "addresses": len(reach),
        "contacts": sum(1 for a in reach.values() if a.team_ids),
        "teams": len(teams),
        "referees": sum(1 for a in reach.values() if a.referee_ids),
        "welcomes": sum(1 for a in reach.values() if a.optin.source != "self"),
    }
