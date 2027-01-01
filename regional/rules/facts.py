"""The facts about one person in one election: the one place that reads them from the region's
seats, teams, institutions and people.

A ``Book`` reads a region once; ``value_of`` gives what one fact box of a rule holds for a
person, in the form the engine's node takes as its run value (``core.rule_graph.nodes``):

* ``seat_now``, ``region_part``, ``team_mentor``, ``institution_admin``: yes or no;
* ``seat_terms``: a whole number;
* ``seat_years``: ``{"years", "ever", "running"}``;
* ``slot_position``: always no, until the scoreboard can read the slot manager (Shape 82).
"""

import datetime
from functools import cached_property

from django.utils import timezone

from regional import institutions, leagues
from regional.models import Member, Seat, StandInTeam

FACT_TYPES = (
    "seat_now",
    "seat_terms",
    "seat_years",
    "region_part",
    "team_mentor",
    "institution_admin",
    "slot_position",
)
_MOST_YEARS = 200


def plus_years(day: datetime.date, years: int) -> datetime.date:
    """The same day ``years`` later; 28 Feb for a 29 Feb that the later year does not have."""
    try:
        return day.replace(year=day.year + years)
    except ValueError:
        return day.replace(year=day.year + years, day=28)


class Book:
    """What a region's tables say about its people on one day, each table read once."""

    def __init__(self, region, today: datetime.date | None = None):
        self.region = region
        self.today = today or timezone.localdate()

    @cached_property
    def members(self) -> dict[int, Member]:
        """The people with a part in the region, by account."""
        rows = Member.objects.filter(region=self.region).select_related("user__regional_profile")
        return {member.user_id: member for member in rows}

    @cached_property
    def seats(self) -> list[Seat]:
        return list(
            Seat.objects.filter(region=self.region).select_related("member__user__regional_profile")
        )

    @cached_property
    def teams(self) -> list[StandInTeam]:
        """The teams with a vote: confirmed by their institution, which a site admin confirmed."""
        return list(
            StandInTeam.objects.filter(
                region=self.region,
                confirmed_at__isnull=False,
                institution__confirmed_at__isnull=False,
            ).select_related("institution", "mentor__regional_profile")
        )

    @cached_property
    def institution_admins(self) -> dict:
        """The accounts that act for a confirmed institution of the region, by id."""
        confirmed = institutions.with_admins(
            self.region.institutions.filter(confirmed_at__isnull=False)
        )
        return {user.pk: user for school in confirmed for user in institutions.admins_of(school)}

    # ---- what the boxes ask --------------------------------------------------------------

    def seats_of(self, user_id: int, settings: dict, election) -> list[Seat]:
        """The person's seats that a seat box means, in the order they started."""
        role, branch, league = (settings.get(key) for key in ("role", "branch", "league"))
        branch = election.branch if branch == "election" else branch
        league = election.league if league == "election" else league
        found = [
            seat
            for seat in self.seats
            if seat.member.user_id == user_id
            and role in ("any", None, seat.role)
            and branch in ("any", "", None, seat.branch)
            and league in ("any", "", None, seat.league)
        ]
        return sorted(found, key=lambda seat: seat.starts_on)

    def teams_of(self, user_id: int, settings: dict, election) -> list[StandInTeam]:
        """The confirmed teams the person mentors that a team box means. "The election's
        league" is the league of a league's election, every league of the branch when a
        chair is elected, and every league for a motion."""
        league = settings.get("league")
        found = [team for team in self.teams if team.mentor_id == user_id]
        if league == "election":
            if election.league:
                return [team for team in found if team.league == election.league]
            if election.branch:
                return [team for team in found if leagues.branch_of(team.league) == election.branch]
            return found
        if league in ("any", "", None):
            return found
        return [team for team in found if team.league == league]

    def terms_in_a_row(self, seats: list[Seat], break_years) -> int:
        """How many of the terms followed one another, counted up to the last. A break
        shorter than ``break_years`` does not start the count again."""
        years = break_years if isinstance(break_years, int) and break_years > 0 else 1
        in_a_row, free_from = 0, None
        for seat in seats:
            in_a_row = 1 if free_from is None or seat.starts_on >= free_from else in_a_row + 1
            free_from = plus_years(seat.last_day, years) + datetime.timedelta(days=1)
        return in_a_row

    def years_since(self, seats: list[Seat]) -> dict:
        """The whole years since the last of the terms ended: a year is over on the day
        after the same date a year later."""
        if not seats:
            return {"years": 0, "ever": False, "running": False}
        last_day = seats[-1].last_day
        if self.today <= last_day:
            return {"years": 0, "ever": True, "running": True}
        years = 0
        while years < _MOST_YEARS and plus_years(last_day, years + 1) < self.today:
            years += 1
        return {"years": years, "ever": True, "running": False}

    def value_of(self, node: dict, user_id: int, election):
        """What the fact box ``node`` holds for the person in ``election``."""
        kind, settings = node.get("type"), node.get("settings")
        settings = settings if isinstance(settings, dict) else {}
        if kind == "region_part":
            return user_id in self.members
        if kind == "seat_now":
            seats = self.seats_of(user_id, settings, election)
            return any(seat.is_current(self.today) for seat in seats)
        if kind == "seat_terms":
            seats = self.seats_of(user_id, settings, election)
            return self.terms_in_a_row(seats, settings.get("break_years"))
        if kind == "seat_years":
            return self.years_since(self.seats_of(user_id, settings, election))
        if kind == "team_mentor":
            return bool(self.teams_of(user_id, settings, election))
        if kind == "institution_admin":
            return user_id in self.institution_admins
        return False  # slot_position, and whatever is no fact

    def facts(self, graph: dict, user_id: int, election) -> dict:
        """``{node id: value}`` for every fact box of ``graph``."""
        return {
            node["id"]: self.value_of(node, user_id, election)
            for node in graph["nodes"]
            if node.get("type") in FACT_TYPES
        }

    def people(self) -> list:
        """Everybody the region knows, each account once: the board as it sits today first
        (in the order of its seats), then the other people with a part in the region, the
        mentors of its confirmed teams and the admins of its confirmed institutions."""
        found = {}
        for seat in self.seats:
            if seat.is_current(self.today):
                found.setdefault(seat.member.user_id, seat.member.user)
        for member in self.members.values():
            found.setdefault(member.user_id, member.user)
        for team in self.teams:
            found.setdefault(team.mentor_id, team.mentor)
        for user_id, user in self.institution_admins.items():
            found.setdefault(user_id, user)
        return list(found.values())


def shown(value) -> str:
    """A fact as the page "Try it on a person" shows it."""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, dict):
        if not value.get("ever"):
            return "never held it"
        return "the term has not ended" if value.get("running") else str(value.get("years", 0))
    return str(value)
