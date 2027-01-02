"""Who can be notified: addresses with an active opt-in that are still a contact or referee.

An opt-in whose address is no longer a team contact or an active referee's login does
nothing (a removed contact or a deactivated referee stops getting mail on the next pass).
"""

from collections.abc import Callable
from dataclasses import dataclass, field

from core.models import AppDevice, NotificationOptIn, TeamContact, TeamFollow


@dataclass
class PushPrefs:
    """Stands in for an opt-in: a push token in the app is the person's own yes to push."""

    manage_token: str = ""
    reminders: bool = True
    changes: bool = True
    source: str = "app"


@dataclass
class FollowerPrefs:
    """Stands in for an opt-in: a follower gets reminders and changes, nothing else."""

    manage_token: str
    reminders: bool = True
    changes: bool = True
    source: str = "follow"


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
    optin: NotificationOptIn | FollowerPrefs | PushPrefs
    team_ids: set[int] = field(default_factory=set)
    referee_ids: set[int] = field(default_factory=set)
    follow_team_ids: set[int] = field(default_factory=set)
    follow_tokens: dict[int, str] = field(default_factory=dict)
    #: ``(kind, id)`` seats from ``AUDIENCE_SOURCES``, e.g. ``("user", 7)``.
    extra_scopes: set[tuple[str, int]] = field(default_factory=set)

    @property
    def reachable(self) -> bool:
        return bool(self.team_ids or self.referee_ids or self.follow_team_ids or self.extra_scopes)

    @property
    def manage_path(self) -> str:
        if isinstance(self.optin, FollowerPrefs):
            return f"/notify/follow/{self.optin.manage_token}/"
        return f"/notify/{self.optin.manage_token}/"

    @property
    def all_team_ids(self) -> set[int]:
        return self.team_ids | self.follow_team_ids


def _fill_seats(result: dict[str, Audience], tournament) -> None:
    """Give each address in ``result`` its teams, referee rows and other seats here."""
    from soccer.models import Referee

    for team_id, email in TeamContact.objects.filter(
        team__league__tournament=tournament
    ).values_list("team_id", "email"):
        if (aud := result.get(email.lower())) is not None:
            aud.team_ids.add(team_id)
    # A referee is reached at the linked account's address, or at the person's email a host
    # recorded (no need to have logged in yet).
    for referee_id, user_email, email in Referee.objects.filter(
        tournament=tournament, active=True
    ).values_list("pk", "person__user__email", "person__email"):
        if (aud := result.get((user_email or email or "").lower())) is not None:
            aud.referee_ids.add(referee_id)
    for source in AUDIENCE_SOURCES:
        for email, scope in source(tournament):
            if (aud := result.get((email or "").lower())) is not None:
                aud.extra_scopes.add(scope)


def push_audience(tournament) -> dict[str, Audience]:
    """``{lower-cased account email: Audience}`` for the accounts whose app takes push and who
    have a role here. The email opt-in plays no part, and nobody follows teams by push."""
    result = {
        email.lower(): Audience(email.lower(), PushPrefs())
        for email in AppDevice.objects.taking_push().values_list("user__email", flat=True)
    }
    if not result:
        return {}
    _fill_seats(result, tournament)
    return {email: aud for email, aud in result.items() if aud.reachable}


def audience(tournament, *, conf=None) -> dict[str, Audience]:
    """``{lower-cased email: Audience}`` for active email opt-ins with a role here."""
    optins = {
        o.email.lower(): o
        for o in NotificationOptIn.objects.filter(
            tournament=tournament, channel="email", opted_out_at__isnull=True
        )
    }
    result = {email: Audience(email, optin) for email, optin in optins.items()}
    include_follows = (
        conf.enabled and conf.public_follow_enabled if conf is not None else follows_on(tournament)
    )
    if not optins and not include_follows:
        return {}
    _fill_seats(result, tournament)
    if include_follows:
        for follow in TeamFollow.objects.filter(
            tournament=tournament, confirmed_at__isnull=False, unsubscribed_at__isnull=True
        ).order_by("pk"):
            email = follow.email.lower()
            aud = result.get(email)
            if aud is None:
                aud = result[email] = Audience(email, FollowerPrefs(follow.token))
            aud.follow_team_ids.add(follow.team_id)
            aud.follow_tokens[follow.team_id] = follow.token
    return {email: aud for email, aud in result.items() if aud.reachable}


def follows_on(tournament) -> bool:
    from core.models import NotificationSettings

    return NotificationSettings.objects.filter(
        tournament=tournament, enabled=True, public_follow_enabled=True
    ).exists()


def enable_counts(tournament, *, conf=None) -> dict:
    """What switching notifications on will reach, for the confirm page."""
    from core.notifications.optin import has_published_anything

    reach = audience(tournament, conf=conf)
    teams = {tid for aud in reach.values() for tid in aud.team_ids}
    return {
        "addresses": len(reach),
        "contacts": sum(1 for a in reach.values() if a.team_ids),
        "teams": len(teams),
        "referees": sum(1 for a in reach.values() if a.referee_ids),
        "followers": sum(len(a.follow_team_ids) for a in reach.values()),
        "welcomes": sum(
            1
            for a in reach.values()
            if isinstance(a.optin, NotificationOptIn) and a.optin.source != "self"
        ),
        # Welcome messages wait for the first publication.
        "published": has_published_anything(tournament.pk),
    }
