"""The calendar's chip filters, as the server reads them (the list view, the page's first paint).

Three states per chip: shown, greyed, hidden. A discipline chip (``d:soccer``) and a league chip
(``l:12``) set the state of everything in them; the worst of the two wins. The team filter picks
teams to focus on: what does not involve one of them is greyed, or hidden when "hide the
others" is on. A match is judged by its own teams; an event by the teams in its scope, so the
team filter keeps every event tied to the team or to its league, its discipline or the whole
tournament. The published chips (the publish-state words of ``core.publish.state``: ``Not
published``, ``Published``, ``Published, changed since``) grey what is in none of the states switched on; an item without a publish state (a run) is in
none. The field type filter keeps what is on a location of one of the picked types (an item
on several locations: on one of them); what has no location stays, a room has no type. The
browser applies the same rules (``static/js/calendar_core.js``): keep the two in step.

Query string: ``hide=d:rescue,l:3``, ``grey=l:4``, ``team=5&team=6``, ``others=hide``,
``pub=not,changed``, ``field_type=1v1,line``. ``review=1`` (the publish bar's "Review on the
calendar") switches on the states that wait for Publish: ``Not published`` and ``Published,
changed since``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from core.ids import parse_pk
from core.publish.state import CHANGED, DRAFT, PUBLISHED, STATE_LABELS

SHOW, GREY, HIDE = "show", "grey", "hide"
_ORDER = {SHOW: 0, GREY: 1, HIDE: 2}

#: The published chips: key -> the publish states (``pub`` of a match or calendar item) in it.
PUB_CHIPS = {
    "not": ("internal", "draft"),
    "published": ("published",),
    "changed": ("changed",),
}
PUB_LABELS = {
    "not": STATE_LABELS[DRAFT],
    "published": STATE_LABELS[PUBLISHED],
    "changed": STATE_LABELS[CHANGED],
}
#: What "Review on the calendar" switches on.
REVIEW_PUB = ("not", "changed")


@dataclass
class FilterState:
    chips: dict = field(default_factory=dict)  # "d:soccer" / "l:12" -> grey | hide
    teams: set = field(default_factory=set)
    hide_others: bool = False
    pub: set = field(default_factory=set)  # published chips switched on (PUB_CHIPS keys)
    field_types: set = field(default_factory=set)  # field type codes; empty: every location

    @property
    def active(self) -> bool:
        return bool(self.chips or self.teams or self.pub or self.field_types)

    def chip(self, key) -> str:
        return self.chips.get(key, SHOW)

    def as_dict(self) -> dict:
        return {
            "chips": dict(self.chips),
            "teams": sorted(self.teams),
            "hideOthers": self.hide_others,
            "pub": sorted(self.pub),
            "fieldTypes": sorted(self.field_types),
        }


def parse(get) -> FilterState:
    """The state in a query string (``request.GET``); unknown keys are ignored."""
    state = FilterState()
    for name, value in (("grey", GREY), ("hide", HIDE)):
        for key in ",".join(get.getlist(name)).split(","):
            if key[:2] in ("d:", "l:") and key[2:]:
                state.chips[key] = value
    state.teams = {pk for t in get.getlist("team") if (pk := parse_pk(t)) is not None}
    state.hide_others = get.get("others") == "hide"
    state.pub = {k for k in ",".join(get.getlist("pub")).split(",") if k in PUB_CHIPS}
    if not state.pub and get.get("review"):
        state.pub = set(REVIEW_PUB)
    state.field_types = {code for code in ",".join(get.getlist("field_type")).split(",") if code}
    return state


def _worst(states) -> str:
    return max(states, key=_ORDER.__getitem__)


def state_of(state: FilterState, discipline, league_id, team_ids) -> str:
    found = [state.chip(f"d:{discipline}"), state.chip(f"l:{league_id}")]
    if state.teams and not (set(team_ids) & state.teams):
        found.append(HIDE if state.hide_others else GREY)
    return _worst(found)


def pub_state(state: FilterState, item: dict) -> str:
    """Greyed when published chips are on and the item's publish state is in none of them."""
    if not state.pub:
        return SHOW
    pub = item.get("pub")
    return SHOW if any(pub in PUB_CHIPS[k] for k in state.pub) else GREY


def match_state(state: FilterState, match: dict, leagues: dict) -> str:
    league = leagues[match["league"]]
    teams = [t for t in (match["homeTeam"], match["awayTeam"]) if t]
    return _worst(
        [state_of(state, league["discipline"], league["id"], teams), pub_state(state, match)]
    )


def event_state(state: FilterState, event: dict, leagues: dict, teams: dict) -> str:
    """``teams``: id -> {"league": id}. An event for the whole competition is always shown by
    the league and team filters."""
    return _worst([_scope_state(state, event, leagues, teams), pub_state(state, event)])


def _scope_state(state: FilterState, event: dict, leagues: dict, teams: dict) -> str:
    """The event's state under the league and team filters."""
    scope = event["scope"]
    if scope["kind"] == "competition":
        return SHOW
    covered = [
        team_id
        for team_id, team in teams.items()
        if team_id in scope["teams"]
        or team["league"] in scope["leagues"]
        or leagues[team["league"]]["discipline"] in scope["disciplines"]
    ]
    if covered:
        best = min(
            (
                state_of(state, leagues[teams[t]["league"]]["discipline"], teams[t]["league"], [t])
                for t in covered
            ),
            key=_ORDER.__getitem__,
        )
        return best
    # A scope with no team in it (an empty league): judge it by its leagues and disciplines.
    found = [
        state_of(state, leagues[lid]["discipline"], lid, [])
        for lid in scope["leagues"]
        if lid in leagues
    ] + [state_of(state, d, None, []) for d in scope["disciplines"]]
    return min(found, key=_ORDER.__getitem__) if found else SHOW


def field_state(state: FilterState, item: dict, location_types: dict) -> str:
    """Hidden when the field type filter is on and none of the item's locations has a picked
    type; an item without a location stays. ``location_types``: location id -> type code."""
    if not state.field_types:
        return SHOW
    ids = item["locations"] if "locations" in item else [item.get("table")]
    ids = [pk for pk in ids if pk is not None]
    if not ids or any(location_types.get(pk) in state.field_types for pk in ids):
        return SHOW
    return HIDE
