"""Reading the hours of one table."""

from core.calendar.hours import TournamentHours


def effective_windows(field, day):
    return TournamentHours(field.tournament, [field]).windows(field, day)
