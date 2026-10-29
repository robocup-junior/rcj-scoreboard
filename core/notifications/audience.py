"""Who can be notified: addresses with an active opt-in that are still a contact or referee.

An opt-in whose address is no longer a team contact or an active referee's login does
nothing (a removed contact or a deactivated referee stops getting mail on the next pass).
"""

from collections.abc import Callable
from dataclasses import dataclass, field

from core.models import NotificationOptIn, TeamContact

#: Other kinds of people who can be notified (#435: the accounts running an event). Each
#: source is ``fn(tournament) -> iterable of (email, (scope_kind, id))``; the scope is where
#: a provider's items for that person are filed (``Item.scope``). A source answers who COULD
#: be notified; the person's own opt-in still decides whether they are.
AUDIENCE_SOURCES: list[Callable] = []
#: ``fn(user, tournament) -> bool``: may this account switch its own emails on or off here?
ROLE_CHECKS: list[Callable] = []


def audience_source(fn: Callable) -> Callable:
    AUDIENCE_SOURCES.append(fn)
    return fn


def role_check(fn: Callable) -> Callable:
    ROLE_CHECKS.append(fn)
    return fn


def has_extra_role(user, tournament) -> bool:
    return any(check(user, tournament) for check in ROLE_CHECKS)


@dataclass
class Audience:
    email: str
    optin: NotificationOptIn
    team_ids: set[int] = field(default_factory=set)
    referee_ids: set[int] = field(default_factory=set)
    #: ``(kind, id)`` seats from ``AUDIENCE_SOURCES``, e.g. ``("user", 7)``.
    extra_scopes: set[tuple[str, int]] = field(default_factory=set)

    @property
    def reachable(self) -> bool:
        return bool(self.team_ids or self.referee_ids or self.extra_scopes)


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
    # A referee is reached at the linked account's address, or at the login email a host
    # recorded (no need to have logged in yet).
    for referee_id, user_email, login_email in Referee.objects.filter(
        tournament=tournament, active=True
    ).values_list("pk", "user__email", "login_email"):
        if (aud := result.get((user_email or login_email or "").lower())) is not None:
            aud.referee_ids.add(referee_id)
    for source in AUDIENCE_SOURCES:
        for email, scope in source(tournament):
            if (aud := result.get((email or "").lower())) is not None:
                aud.extra_scopes.add(scope)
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
