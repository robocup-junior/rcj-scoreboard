"""The region's board: who sits on it today, and how long a chair may stay."""

import datetime

from django.utils import timezone

from regional import leagues
from regional.models import Member, Region, Seat

#: A chair serves at most this many terms in a row (Bylaw Template, Art. 4.2) ...
CHAIR_TERMS_IN_A_ROW = 2
#: ... and may stand again this many years after the last of them ended.
CHAIR_BREAK_YEARS = 1


def plus_years(day: datetime.date, years: int) -> datetime.date:
    """The same day ``years`` later; 28 Feb for a 29 Feb that the later year does not have."""
    try:
        return day.replace(year=day.year + years)
    except ValueError:
        return day.replace(year=day.year + years, day=28)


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
    """Why ``member`` may not stand for chair of ``branch`` today; empty when they may.

    Two terms in a row is the most; after them the person sits out for a year. A break shorter
    than that year does not start the count again.
    """
    today = today or timezone.localdate()
    terms = sorted(
        Seat.objects.filter(member=member, role=Seat.Role.CHAIR, branch=branch),
        key=lambda seat: seat.starts_on,
    )
    in_a_row = 0
    free_from = None
    for seat in terms:
        in_a_row = 1 if free_from is None or seat.starts_on >= free_from else in_a_row + 1
        free_from = plus_years(seat.last_day, CHAIR_BREAK_YEARS) + datetime.timedelta(days=1)
    if in_a_row >= CHAIR_TERMS_IN_A_ROW and today < free_from:
        return (
            f"{member.name} has been chair for {CHAIR_TERMS_IN_A_ROW} terms in a row and may "
            f"stand again from {free_from:%-d %b %Y}."
        )
    return ""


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
