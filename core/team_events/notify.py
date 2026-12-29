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
* the reminders are the event's own item rule (``event:<pk>``) when it has one, else the reminder
  rules of its event category (``core.notifications.reminders``; an item rule ``event:<pk>`` adds fixed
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

from django.utils import timezone

from core.models import Team
from core.notifications.audience import audience, audience_source, role_check
from core.notifications.items import Item, provider
from core.notifications.reminders_describe import scope_target
from core.team_events.categories import attach_labels, shown_label
from core.team_events.display import published_view
from core.team_events.models import SEAT_ROWS, VENUE_KINDS, TeamEvent


def linked_referees(directory, referee_ids) -> set[int]:
    """The active referees among ``referee_ids`` who can be notified (a linked account or a login
    email recorded by a host)."""
    return {
        r
        for r in referee_ids
        if r in directory.referees
        and directory.referees[r]["active"]
        and (directory.referees[r]["user_id"] or directory.referees[r]["email"])
    }


def reached_scopes(tournament, events, directory, *, as_seen: bool) -> dict:
    """``{event pk: Recipients}``: who each event's audience reaches (as people saw it at the
    last Publish when ``as_seen``, else as saved)."""
    from core import audience as audience_module
    from core import audience_readers

    out = {}
    for event in events:
        a = (
            audience_readers.seen(event, directory)
            if as_seen
            else audience_readers.effective(event)
        )
        out[event.pk] = audience_module.resolve(tournament, a, directory)
    return out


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


@audience_source
def team_contact_sources(tournament):
    """The contacts of a team by kind, for events that tell only its members or only its
    mentors (scopes ``("team_member", id)`` and ``("team_mentor", id)``)."""
    from core.models import TeamContact

    for team_id, email, kind in TeamContact.objects.filter(
        team__league__tournament=tournament
    ).values_list("team_id", "email", "kind"):
        yield email, (f"team_{kind}", team_id)


@role_check
def may_toggle_event_emails(user, tournament) -> bool:
    return notifiable_users(tournament).filter(pk=user.pk).exists()


@provider
def team_event_items(tournament) -> list[Item]:
    events = list(
        TeamEvent.objects.filter(
            tournament=tournament, published_at__isnull=False
        ).prefetch_related(
            "teams__league", "leagues", "staff_referees", "staff_users", "fields", *SEAT_ROWS
        )
    )
    if not events:
        return []
    from core import audience as audience_module

    directory = audience_module.Directory(tournament)
    reach = reached_scopes(tournament, events, directory, as_seen=True)
    now = timezone.now()
    team_ids = set().union(*(r.teams for r in reach.values()))
    league_of = dict(Team.objects.filter(pk__in=team_ids).values_list("pk", "league_id"))
    items = []
    events = published_view(attach_labels(tournament, events))
    for event in events:
        # Category changes take effect at Publish, including becoming a venue-only item.
        if event.kind in VENUE_KINDS:
            continue
        fp = {
            "start": event.starts_at.isoformat(),
            "field": event.place_label,
            "name": event.name,
            "status": event.status,
        }
        who = reach[event.pk]
        # A referee briefing is for the referees it names, not for the teams in its scope.
        briefing = event.kind == TeamEvent.Kind.BRIEFING
        scopes = []
        if not briefing:
            for team_id in sorted(who.teams):
                kinds = who.team_kinds.get(team_id, set(directory.contact_kinds))
                if kinds >= set(directory.contact_kinds):
                    scopes.append(("team", team_id))
                else:
                    scopes += [(f"team_{kind}", team_id) for kind in sorted(kinds)]
        referees = linked_referees(directory, who.referees)
        referees |= linked_referees(
            directory,
            {
                pk
                for pk, row in directory.referees.items()
                if row["user_id"] is not None and row["user_id"] in who.users
            },
        )
        scopes += [("referee", referee_id) for referee_id in sorted(referees)]
        accounts = set(who.users) | {
            directory.volunteers[v]["user_id"]
            for v in who.volunteers
            if directory.volunteers[v]["user_id"]
        }
        scopes += [("user", user_id) for user_id in sorted(accounts)]
        discipline, scope_league = scope_target(event)
        for scope in scopes:
            team_id = scope[1] if scope[0].startswith("team") else None
            items.append(
                Item(
                    key=f"event:{event.pk}",
                    scope=scope,
                    title=event.name,
                    start=event.starts_at,
                    fp=fp,
                    finished=event.ends_at < now,
                    cancelled=event.is_cancelled,
                    extra={"kind_label": shown_label(event)},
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
    from core import audience as audience_module
    from core import audience_readers

    events = list(events)
    directory = audience_module.Directory(tournament)
    reach = reached_scopes(tournament, events, directory, as_seen=False)
    team_ids = set().union(*(r.teams for r in reach.values())) if events else set()
    staff_ids = set()
    staff_scopes = set()
    contact_emails = set()
    for r in reach.values():
        staff_ids |= linked_referees(directory, audience_readers.referee_ids_of(r, directory))
        staff_scopes |= {("user", u) for u in audience_readers.user_ids_of(r, directory)}
        contact_emails |= {e for kind in r.contacts.values() for _, e in kind}
    public = any(e.public for e in events)
    addresses, staff_addresses = set(), set()
    for email, aud in audience(tournament).items():
        if email in contact_emails or (public and aud.follow_team_ids & team_ids):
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
