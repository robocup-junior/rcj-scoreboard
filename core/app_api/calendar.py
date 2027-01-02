"""What a person still has to do, over all tournaments, for the app's calendar (#746).

The rows come from ``core.ical.providers``, which also fills the calendar links of "My schedule"
and of a team, so the app and those feeds cannot differ.
"""

from __future__ import annotations

from django.db.models import Q
from django.urls import reverse
from django.utils import translation

from core.i18n import content
from core.i18n.choice import supported
from core.ical.export import ExportItem, ExportRequest
from core.ical.providers import collect_items
from core.models import (
    Person,
    Team,
    TeamContact,
    TeamEvent,
    Tournament,
    TournamentMembership,
)
from core.models.hours import tournament_tz

MAX_ITEMS = 100


def _tournaments(user):
    """The running tournaments the person has anything to do with."""
    contacts = TeamContact.objects.filter(email__iexact=user.email)
    # One subquery each: joined together, their rows would multiply with each other.
    return Tournament.objects.filter(
        Q(pk__in=TournamentMembership.objects.filter(user=user).values("tournament"))
        | Q(pk__in=Person.objects.filter(user=user).values("tournament"))
        | Q(pk__in=TeamEvent.objects.filter(staff_users=user).values("tournament"))
        | Q(pk__in=contacts.values("team__league__tournament")),
        is_archived=False,
    )


def _own_items(tournament, user, now) -> tuple[list[ExportItem], str | None]:
    """The person's own tasks: as a referee what "My schedule" shows, else as an account."""
    referee = (
        tournament.referees.filter(person__user=user, person__status=Person.Status.APPROVED)
        .select_related("person__user")
        .first()
    )
    if referee is None:
        return collect_items(ExportRequest(tournament, "user", user=user, now=now)), None
    request = ExportRequest(tournament, "referee", referee=referee, now=now)
    return collect_items(request), reverse("tournament:my_matches", args=[tournament.slug])


def _found(tournament, user, now) -> list[tuple[ExportItem, str | None]]:
    """The person's own tasks and those of their teams, each with the page that shows it."""
    items, url = _own_items(tournament, user, now)
    found = [(item, url) for item in items]
    teams = Team.objects.filter(
        league__tournament=tournament, contacts__email__iexact=user.email
    ).select_related("league__tournament")
    for team in teams.distinct():
        url = reverse(
            "tournament:team_schedule", args=[tournament.slug, team.league.abbrev, team.pk]
        )
        request = ExportRequest(tournament, "team", team=team, now=now)
        found += [(item, url) for item in collect_items(request)]
    return found


def calendar_items(user, now) -> list[dict]:
    """The rows for the app, in the person's language, like a calendar link of theirs."""
    rows = []
    for tournament in _tournaments(user):
        with translation.override(supported(user.language) or content.main_language(tournament)):
            found = _found(tournament, user, now)
        zone, seen = tournament_tz(tournament), set()
        for item, url in found:
            if item.key in seen or item.finished or item.ends_at <= now:
                continue
            seen.add(item.key)  # an item of two teams, or of a referee and a team, once
            rows.append(
                (
                    item.starts_at,
                    {
                        "key": f"{tournament.pk}-{item.key}",
                        "title": item.summary,
                        "location": item.location,
                        "start": item.starts_at.astimezone(zone).isoformat(),
                        "end": item.ends_at.astimezone(zone).isoformat(),
                        "url": url,
                    },
                )
            )
    rows.sort(key=lambda row: (row[0], row[1]["key"]))
    return [row for _start, row in rows[:MAX_ITEMS]]
