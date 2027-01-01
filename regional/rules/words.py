"""The words for the boxes of an election rule: what a box asks for (for the sentence a rule
is shown as) and what it found for one person (for the reasons of an answer).

``Words`` knows what "the election's branch" and "the election's league" are called: "that
branch" in a rule's sentence, which is about every election of its kind, and "the Junior
branch" once an election is asked about.
"""

from dataclasses import dataclass

from core.rule_graph.units import decimal_text, parse_decimal
from regional import leagues
from regional.rules import defaults

PARTS = "founder, institution admin, mentor of a team or board member"
_POSITIONS = {
    "trustee": "an RCF trustee",
    "executive": "a RoboCupJunior executive",
    "committee": "a committee member",
}
_FLIPPED = {"lt": "gt", "lte": "gte", "gt": "lt", "gte": "lte", "eq": "eq"}
_NOT = {"lt": "gte", "lte": "gt", "gt": "lte", "gte": "lt"}
_COUNT = {
    "lt": "fewer than",
    "lte": "at most",
    "gt": "more than",
    "gte": "at least",
    "eq": "exactly",
}
_AGO = {**_COUNT, "lt": "less than"}
_IS = {
    "lt": "is less than",
    "lte": "is at most",
    "gt": "is more than",
    "gte": "is at least",
    "eq": "is equal to",
}


def flipped(op: str) -> str:
    """The comparison read from its other side."""
    return _FLIPPED.get(op, "lt")


def number(value) -> str:
    """A stored number as a person writes it; "?" for what is none."""
    try:
        return decimal_text(parse_decimal(value))
    except ValueError, TypeError:
        return "?"


def _many(value, word: str) -> str:
    return f"{value} {word}" if str(value) == "1" else f"{value} {word}s"


@dataclass(frozen=True)
class Seat:
    """How a seat box's seat is named: as a title ("chair of that branch"), or, for any seat,
    by where it is ("on the board")."""

    title: str
    where: str

    @property
    def holds(self) -> str:
        return f"is {self.title}" if self.title else f"holds a seat {self.where}"

    @property
    def hold(self) -> str:
        return f"are {self.title}" if self.title else f"hold a seat {self.where}"

    @property
    def holds_not(self) -> str:
        return f"is not {self.title}" if self.title else f"holds no seat {self.where}"

    @property
    def held(self) -> str:
        return f"has been {self.title}" if self.title else f"has held a seat {self.where}"

    @property
    def have_held(self) -> str:
        return f"have been {self.title}" if self.title else f"have held a seat {self.where}"

    @property
    def never(self) -> str:
        if self.title:
            return f"has never been {self.title}"
        return f"has never held a seat {self.where}"

    @property
    def term(self) -> str:
        return f"term as {self.title}" if self.title else f"term in a seat {self.where}"

    @property
    def terms(self) -> str:
        return f"terms as {self.title}" if self.title else f"terms in a seat {self.where}"


@dataclass(frozen=True)
class Words:
    region: str = "the region"
    #: What the election's branch and league are called; empty when the vote has none.
    branch: str = ""
    league: str = ""

    @classmethod
    def for_kind(cls, kind: str) -> Words:
        """For the sentence of a rule: it holds for every election of ``kind``."""
        return cls(
            branch="that branch" if kind != defaults.MOTION else "",
            league="that league" if kind == defaults.LEAGUE_REP else "",
        )

    @classmethod
    def for_election(cls, election) -> Words:
        branch = leagues.BRANCH_NAMES.get(election.branch)
        return cls(
            region=election.region.name,
            branch=f"the {branch} branch" if branch else "",
            league=leagues.league_name(election.league) if election.league else "",
        )

    def _league(self, settings: dict) -> str:
        league = settings.get("league")
        if league == "election":
            return self.league
        if not isinstance(league, str) or league in ("", "any"):
            return ""
        return leagues.league_name(league)

    def _branch(self, settings: dict) -> str:
        branch = settings.get("branch")
        if branch == "election":
            return self.branch
        name = leagues.BRANCH_NAMES.get(branch) if isinstance(branch, str) else None
        return f"the {name} branch" if name else ""

    def seat(self, settings: dict) -> Seat:
        league, branch = self._league(settings), self._branch(settings)
        role = settings.get("role")
        if role == "chair":
            return Seat(f"chair of {branch}" if branch else "chair", "")
        if role == "league_rep":
            if league:
                return Seat(f"the representative of {league}", "")
            return Seat(
                f"a league representative in {branch}" if branch else "a league representative", ""
            )
        if role == "member":
            return Seat(f"a board member in {branch}" if branch else "a board member", "")
        if league:
            return Seat("", f"for {league}")
        return Seat("", f"in {branch}" if branch else "on the board")

    def team(self, settings: dict) -> str:
        """Which teams a team box means: "a confirmed team of that league"."""
        league = self._league(settings)
        if not league and settings.get("league") == "election" and self.branch:
            league = f"a league of {self.branch}"
        return f"a confirmed team of {league}" if league else "a confirmed team"

    def position(self, settings: dict) -> str:
        return _POSITIONS.get(settings.get("position"), "in the slot manager")

    # ---- what a box asks for: (after "somebody who", after "if") ----------------------------

    def asks(self, node: dict) -> tuple[str, str] | None:
        """What a yes / no fact box asks for, as ``(who, they)``: "has a part in the region"
        and "they have a part in the region". None for a box that is no such fact."""
        kind, settings = node.get("type"), node.get("settings") or {}
        if kind == "region_part":
            part = f"a part in {self.region} ({PARTS})"
            return f"has {part}", f"they have {part}"
        if kind == "seat_now":
            seat = self.seat(settings)
            return seat.holds, f"they {seat.hold}"
        if kind == "seat_years":  # its yes / no port: held it before
            seat = self.seat(settings)
            return f"{seat.held} before", f"they {seat.have_held} before"
        if kind == "team_mentor":
            team = self.team(settings)
            return f"is the mentor of {team}", f"they are the mentor of {team}"
        if kind == "institution_admin":
            found = f"for a confirmed institution of {self.region}"
            return f"acts {found}", f"they act {found}"
        if kind == "slot_position":
            found = f"{self.position(settings)} (the scoreboard cannot read that yet, so nobody is)"
            return f"is {found}", f"they are {found}"
        return None

    def asks_count(self, node: dict, op: str, limit) -> tuple[str, str] | None:
        """What a comparison of a number fact with a fixed number asks for, as ``(who,
        they)``; None when ``node`` is no number fact."""
        kind, seat = node.get("type"), self.seat(node.get("settings") or {})
        if kind == "seat_terms":
            span = f"for {_COUNT[op]} {_many(limit, 'term')} in a row"
            return f"{seat.held} {span}", f"they {seat.have_held} {span}"
        if kind == "seat_years":
            ago = f"{_AGO[op]} {_many(limit, 'year')} ago"
            return f"ended their last {seat.term} {ago}", f"their last {seat.term} ended {ago}"
        return None

    def quantity(self, node: dict) -> str:
        """A number box as a noun, for a comparison that has no sentence of its own."""
        kind, settings = node.get("type"), node.get("settings") or {}
        if kind == "number":
            return number(settings.get("value"))
        if kind == "seat_terms":
            return f"the number of {self.seat(settings).terms} in a row"
        if kind == "seat_years":
            return f"the years since the last {self.seat(settings).term} ended"
        return f"“{node.get('label') or kind}”"

    @staticmethod
    def compares(op: str) -> str:
        return _IS.get(op, _IS["gt"])

    # ---- what a box found for one person ---------------------------------------------------

    def found(self, node: dict, name: str, value: bool) -> str:
        """What a yes / no fact box found for ``name``, as a sentence."""
        kind, settings = node.get("type"), node.get("settings") or {}
        if kind == "region_part":
            if value:
                return f"{name} has a part in {self.region}."
            return f"{name} has no part in {self.region} ({PARTS})."
        if kind == "seat_now":
            seat = self.seat(settings)
            return f"{name} {seat.holds if value else seat.holds_not} today."
        if kind == "seat_years":
            seat = self.seat(settings)
            return f"{name} {seat.held} before." if value else f"{name} {seat.never}."
        if kind == "team_mentor":
            return f"{name} is {'' if value else 'not '}the mentor of {self.team(settings)}."
        if kind == "institution_admin":
            found = f"for a confirmed institution of {self.region}"
            return f"{name} acts {found}." if value else f"{name} does not act {found}."
        if kind == "slot_position":
            return (
                "The scoreboard cannot read the slot manager yet, so nobody counts as "
                f"{self.position(settings)}."
            )
        return f"“{node.get('label') or kind}” says {'yes' if value else 'no'}."

    def found_count(self, node: dict, name: str, fact, op: str, limit, result: bool) -> str | None:
        """What a comparison of a number fact with a fixed number found for ``name``; ``fact``
        is the box's value (``regional.rules.facts``). None when ``node`` is no number fact."""
        kind, seat = node.get("type"), self.seat(node.get("settings") or {})
        if kind == "seat_terms":
            if not fact:
                return f"{name} {seat.never}."
            return f"{name} {seat.held} for {_many(fact, 'term')} in a row."
        if kind == "seat_years":
            if not fact.get("ever"):
                return f"{name} {seat.never}."
            if fact.get("running"):
                return f"{name}'s {seat.term} has not ended."
            if op == "eq" and not result:
                return f"{name}'s last {seat.term} ended {_many(fact['years'], 'year')} ago."
            said = op if result else _NOT[op]
            return f"{name}'s last {seat.term} ended {_AGO[said]} {_many(limit, 'year')} ago."
        return None
