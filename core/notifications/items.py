"""Schedule items that notifications track, one list per audience member.

Each app reads one tournament and returns ``Item`` rows (``LeagueApp.notices``). ``scope`` is
``("team", id)`` or ``("referee", id)``; the planner gives a person the items of every team and referee seat
their address holds. ``fp`` is the fingerprint: the facts a person is told about, as plain
JSON. A change is "the fingerprint differs from what they last knew".

Never put other contacts, phone numbers, Discord handles, referee names (in team messages),
portal tokens or results in ``fp`` or ``title``: they end up in mail bodies.
"""

from dataclasses import dataclass, field
from datetime import datetime

from core import league_apps
from core.notifications import reminders


@dataclass
class Item:
    key: str
    scope: tuple[str, int]
    title: str
    start: datetime | None
    fp: dict
    finished: bool = False
    #: A reminder is pointless once the item is cancelled.
    cancelled: bool = False
    extra: dict = field(default_factory=dict)
    #: ``False``: not for people who only follow a team (they get public items only).
    public: bool = True
    #: What a reminder rule matches on (``core.notifications.reminders.Target``): the event category
    #: (``match``, ``shift``, ``briefing`` ...), the discipline, the league and, for a team's
    #: item, the team. ``rule_key`` is the key an item-level rule is stored under; it is
    #: shared by everyone the item concerns (``shift:12`` is every referee of match 12).
    category: str = ""
    discipline: str = ""
    league_id: int | None = None
    team_id: int | None = None
    rule_key: str = ""

    @property
    def target(self) -> reminders.Target:
        return reminders.Target(
            self.category, self.discipline, self.league_id, self.team_id, self.rule_key
        )


def display_opponent(name: str, known: bool) -> str:
    """The opponent as a person reads it: a placeholder ("Winner of IR#2:SF1") humanized."""
    if known:
        return name
    from soccer.fixtures.labels import humanize_placeholder

    return humanize_placeholder(name)


def all_items(tournament) -> list[Item]:
    """What the sports tell people about, then the calendar items."""
    from core.team_events.notify import team_event_items

    items = [item for app in league_apps.apps() for item in app.notices(tournament)]
    return items + team_event_items(tournament)


def items_by_scope(tournament) -> dict[tuple[str, int], list[Item]]:
    """Every item under the team or seat it is for. An event of several teams is one item per
    team, all with the same key."""
    found: dict[tuple[str, int], list[Item]] = {}
    for item in all_items(tournament):
        found.setdefault(item.scope, []).append(item)
    return found
