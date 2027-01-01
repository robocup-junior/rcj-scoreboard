"""The region's board: who sits on it today, and how long a chair may stay."""

import datetime

from django.utils import timezone

from regional import leagues
from regional.models import Election, Member, Region, Seat
from regional.rules import defaults, in_force
from regional.rules.facts import Book, plus_years


def term_end(start: datetime.date, years: int) -> datetime.date:
    """The last day of a term of ``years`` years that starts on ``start``."""
    return plus_years(start, years) - datetime.timedelta(days=1)


def current_seats(region: Region, today: datetime.date | None = None) -> list[Seat]:
    today = today or timezone.localdate()
    seats = Seat.objects.filter(region=region, starts_on__lte=today, ends_on__gte=today)
    return [
        seat
        for seat in seats.select_related("member__user__regional_profile")
        if seat.is_current(today)
    ]


def branches(region: Region) -> list[str]:
    """The branches (Junior, Major) the region's leagues belong to, Junior first."""
    found = {leagues.branch_of(key) for key in region.leagues}
    return [branch for branch in (leagues.JUNIOR, leagues.MAJOR) if branch in found]


def chair_bar(member: Member, branch: str, today: datetime.date | None = None) -> str:
    """Why ``member`` may not be chair of ``branch`` from ``today``; empty when they may.

    It is the rule of the region's bylaws on who may stand as chair, asked as if a chair of
    that branch were elected on that day. Until a board changes the rule: two terms in a row
    is the most; after them the person sits out for a year, and a break shorter than that
    year does not start the count again.
    """
    asked = Election(region=member.region, kind=Election.Kind.CHAIR, branch=branch)
    ruling = in_force.ruling(asked, defaults.STAND, Book(member.region, today))
    answer = ruling.of(member.user)
    if answer.yes:
        return ""
    return answer.reason or f"The rules do not let {member.name} stand as chair."


def seat_winner(election, member: Member, today: datetime.date | None = None) -> Seat:
    """Give ``member`` the seat ``election`` was held for, from today for the election's term.

    Whoever held that seat until now leaves it the day before.
    """
    today = today or timezone.localdate()
    role = Seat.Role.CHAIR if election.kind == election.Kind.CHAIR else Seat.Role.LEAGUE_REP
    held = Seat.objects.filter(
        region=election.region, role=role, branch=election.branch, league=election.league
    )
    for seat in held:
        if seat.is_current(today):
            seat.left_on = today - datetime.timedelta(days=1)
            seat.save(update_fields=["left_on"])
    return Seat.objects.create(
        region=election.region,
        member=member,
        role=role,
        branch=election.branch,
        league=election.league,
        starts_on=today,
        ends_on=term_end(today, election.term_years),
        election=election,
    )
