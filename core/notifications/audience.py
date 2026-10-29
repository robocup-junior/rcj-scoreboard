"""Who can be notified: addresses with an active opt-in that are still a contact or referee.

An opt-in whose address is no longer a team contact or an active referee's login does
nothing (a removed contact or a deactivated referee stops getting mail on the next pass).
"""

from dataclasses import dataclass, field

from core.models import NotificationOptIn, TeamContact, TeamFollow


@dataclass
class FollowerPrefs:
    """Stands in for an opt-in: a follower gets reminders and changes, nothing else."""

    manage_token: str
    reminders: bool = True
    changes: bool = True
    source: str = "follow"


@dataclass
class Audience:
    email: str
    optin: NotificationOptIn | FollowerPrefs
    team_ids: set[int] = field(default_factory=set)
    referee_ids: set[int] = field(default_factory=set)
    follow_team_ids: set[int] = field(default_factory=set)

    @property
    def reachable(self) -> bool:
        return bool(self.team_ids or self.referee_ids or self.follow_team_ids)

    @property
    def manage_path(self) -> str:
        if isinstance(self.optin, FollowerPrefs):
            return f"/notify/follow/{self.optin.manage_token}/"
        return f"/notify/{self.optin.manage_token}/"

    @property
    def all_team_ids(self) -> set[int]:
        return self.team_ids | self.follow_team_ids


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
    if not optins and not follows_on(tournament):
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
    if follows_on(tournament):
        for follow in TeamFollow.objects.filter(
            tournament=tournament, confirmed_at__isnull=False, unsubscribed_at__isnull=True
        ).order_by("pk"):
            email = follow.email.lower()
            aud = result.get(email)
            if aud is None:
                aud = result[email] = Audience(email, FollowerPrefs(follow.token))
            aud.follow_team_ids.add(follow.team_id)
    return {email: aud for email, aud in result.items() if aud.reachable}


def follows_on(tournament) -> bool:
    from core.models import NotificationSettings

    return NotificationSettings.objects.filter(
        tournament=tournament, enabled=True, public_follow_enabled=True
    ).exists()


def enable_counts(tournament) -> dict:
    """What switching notifications on will reach, for the confirm page."""
    reach = audience(tournament)
    teams = {tid for aud in reach.values() for tid in aud.team_ids}
    return {
        "addresses": len(reach),
        "contacts": sum(1 for a in reach.values() if a.team_ids),
        "teams": len(teams),
        "referees": sum(1 for a in reach.values() if a.referee_ids),
        "followers": TeamFollow.objects.filter(
            tournament=tournament, confirmed_at__isnull=False, unsubscribed_at__isnull=True
        ).count(),
        "welcomes": sum(1 for a in reach.values() if a.optin.source != "self"),
    }
