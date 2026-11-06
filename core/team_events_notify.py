"""Team events as notification items (#435 E5).

One provider for ``core.notifications.items``; the planner, outbox, batching, opt-in, log and
"Why wasn't I notified?" are #184's. A calendar event is announced as a schedule item of every
team in its scope (its own teams, the teams of its leagues and disciplines, or every team for
the whole competition, as of now):

* ``draft`` events produce nothing; ``teams`` events go to the teams' opted-in contacts;
  ``public`` events also to people who follow a team.
* a time or place change, a cancellation, a team added or removed and a newly published event
  all reach people as #184's "new / changed / no longer" lines, batched and revert-suppressed
  by the planner, so a first publish of 150 interview slots is one message per contact.
* the reminders are the event's own ``reminder_lead_minutes`` when set, else the reminder
  rules of its event category (``core.reminders``; an item rule ``event:<pk>`` adds fixed
  times); the wording reads "Interview in 15 minutes, Room B".
* the people running an event (its linked referees, and referees linked to its accounts) get
  the same items on their own referee seat: a reminder and the same change lines ("when
  assigned to referee, to interview etc."). They need their own #184 opt-in, like anyone, and
  an account that is not a referee in this tournament has no seat to notify.
* accounts that run an event (volunteer and staff accounts, not only referees) are a #184 audience
  of their own: each has an opt-in toggle (self-service on "Events you run", or recorded by a
  host with consent on the "People running events" page) and is told as above. They are filed
  under the scope ``("user", id)``.
* never in an item: the staff note, the staff's names, other teams.
"""

from __future__ import annotations

from types import SimpleNamespace

from django.utils import timezone

from core.event_categories import attach_labels
from core.models import Team
from core.notifications.audience import audience, audience_source, role_check
from core.notifications.items import Item, provider
from core.reminders_describe import scope_target
from core.team_event_models import VENUE_KINDS, TeamEvent
from core.team_events import audiences, published_view, seen_audiences


class _All:
    def __init__(self, pks):
        self._rows = [SimpleNamespace(pk=pk) for pk in sorted(pks)]

    def all(self):
        return self._rows


def seen_people(event):
    """The people running ``event`` as published (the snapshot's ``people``), else as saved:
    something with ``tournament_id``, ``staff_users`` and ``staff_referees`` for
    ``staff_referee_ids``."""
    snap = event.published_snapshot
    if snap is None or "people" not in snap:
        return event
    people = snap["people"]
    return SimpleNamespace(
        pk=event.pk,
        tournament_id=event.tournament_id,
        staff_users=_All(people.get("users", ())),
        staff_referees=_All(people.get("referees", ())),
    )


def staff_referee_ids(events) -> dict[int, set[int]]:
    """``{event pk: referee ids}`` of the active, login-linked referees running each event:
    those linked on the event and the referees linked to the accounts linked on it."""
    from soccer.models import Referee

    events = list(events)
    user_ids = {user.pk for event in events for user in event.staff_users.all()}
    by_user = (
        dict(
            Referee.objects.filter(
                tournament_id__in={e.tournament_id for e in events},
                active=True,
                user_id__in=user_ids,
            ).values_list("user_id", "pk")
        )
        if user_ids
        else {}
    )
    linked = set(
        Referee.objects.filter(
            pk__in={r.pk for e in events for r in e.staff_referees.all()},
            active=True,
        )
        .exclude(user__isnull=True, login_email="")
        .values_list("pk", flat=True)
    )
    found = {}
    for event in events:
        ids = {r.pk for r in event.staff_referees.all() if r.pk in linked}
        ids |= {by_user[u.pk] for u in event.staff_users.all() if u.pk in by_user}
        found[event.pk] = ids
    return found


def notifiable_users(tournament):
    """Accounts that may be notified about events here: those who can be chosen to run one
    (roles, host seats, volunteers) and those already running one."""
    from core.forms.team_event import staff_users_for
    from core.models import User

    ids = set(staff_users_for(tournament).values_list("pk", flat=True))
    ids |= set(
        TeamEvent.objects.filter(tournament=tournament).values_list("staff_users", flat=True)
    )
    ids.discard(None)
    return User.objects.filter(pk__in=ids, is_active=True).exclude(email="")


@audience_source
def staff_account_sources(tournament):
    for user_id, email in notifiable_users(tournament).values_list("pk", "email"):
        yield email, ("user", user_id)


@role_check
def may_toggle_event_emails(user, tournament) -> bool:
    return notifiable_users(tournament).filter(pk=user.pk).exists()


@provider
def team_event_items(tournament) -> list[Item]:
    events = list(
        TeamEvent.objects.filter(tournament=tournament, published_at__isnull=False)
        # Venue-level events (lunch, blocked periods, soft blocks, notes) were never announced.
        .exclude(kind__in=VENUE_KINDS)
        .prefetch_related("teams__league", "leagues", "staff_referees", "staff_users", "fields")
    )
    if not events:
        return []
    members = seen_audiences(events)
    people = {e.pk: seen_people(e) for e in events}
    staff = staff_referee_ids(people.values())
    now = timezone.now()
    team_ids = set().union(*members.values())
    league_of = dict(Team.objects.filter(pk__in=team_ids).values_list("pk", "league_id"))
    items = []
    events = published_view(attach_labels(tournament, events))
    for event in events:
        fp = {
            "start": event.starts_at.isoformat(),
            "field": event.place_label,
            "name": event.name,
            "status": event.status,
        }
        # A referee briefing is for the referees running it, not for the teams in its scope.
        briefing = event.kind == TeamEvent.Kind.BRIEFING
        scopes = [] if briefing else [("team", team_id) for team_id in sorted(members[event.pk])]
        scopes += [("referee", referee_id) for referee_id in sorted(staff[event.pk])]
        scopes += [
            ("user", user.pk)
            for user in sorted(people[event.pk].staff_users.all(), key=lambda u: u.pk)
        ]
        discipline, scope_league = scope_target(event)
        for scope in scopes:
            team_id = scope[1] if scope[0] == "team" else None
            items.append(
                Item(
                    key=f"event:{event.pk}",
                    scope=scope,
                    title=event.name,
                    start=event.starts_at,
                    fp=fp,
                    finished=event.ends_at < now,
                    cancelled=event.is_cancelled,
                    extra={"kind_label": event.get_kind_display()},
                    lead_minutes=event.reminder_lead_minutes,
                    public=event.public,
                    category=event.kind,
                    discipline=discipline,
                    league_id=league_of.get(team_id) or scope_league,
                    team_id=team_id,
                    rule_key=f"event:{event.pk}",
                )
            )
    return items


def affected_recipients(tournament, events) -> dict | None:
    """What publishing ``events`` will tell people: the audience of their working values, since
    that is what the snapshot becomes.

    ``None`` when notifications are not switched on for the tournament: nobody is told.
    """
    from core.models import NotificationSettings

    conf = NotificationSettings.objects.filter(tournament=tournament, enabled=True).first()
    if conf is None:
        return None
    events = list(events)
    team_ids = set().union(*audiences(events).values()) if events else set()
    staff_ids = set().union(*staff_referee_ids(events).values()) if events else set()
    staff_scopes = {("user", u.pk) for e in events for u in e.staff_users.all()}
    public = any(e.public for e in events)
    addresses, staff_addresses = set(), set()
    for email, aud in audience(tournament).items():
        if aud.team_ids & team_ids or (public and aud.follow_team_ids & team_ids):
            addresses.add(email)
        if aud.referee_ids & staff_ids or aud.extra_scopes & staff_scopes:
            addresses.add(email)
            staff_addresses.add(email)
    return {
        "addresses": len(addresses),
        "staff": len(staff_addresses),
        "teams": len(team_ids),
        "events": len(events),
        "batch_minutes": conf.batch_minutes,
        "reminders": conf.reminders_enabled,
    }
