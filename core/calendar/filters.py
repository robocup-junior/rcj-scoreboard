"""The calendar's chip filters, as the server reads them (the list view, the page's first paint).

Three states per chip: shown, greyed, hidden. A discipline chip (``d:soccer``) and a league chip
(``l:12``) set the state of everything in them; the worst of the two wins. The team filter picks
teams to focus on: what does not involve one of them is greyed, or hidden when "hide the
others" is on. A match is judged by its own teams; an event by the teams in its scope, so the
team filter keeps every event tied to the team or to its league, its discipline or the whole
tournament. The field type filter keeps what is on a location of one of the picked types (an item
on several locations: on one of them); what has no location stays, a room has no type. The
browser applies the same rules (``static/js/calendar_app.js``): keep the two in step.

Query string: ``hide=d:rescue,l:3``, ``grey=l:4``, ``team=5&team=6``, ``others=hide``,
``field_type=1v1,line``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from core.ids import parse_pk

SHOW, GREY, HIDE = "show", "grey", "hide"
_ORDER = {SHOW: 0, GREY: 1, HIDE: 2}


@dataclass
class FilterState:
    chips: dict = field(default_factory=dict)  # "d:soccer" / "l:12" -> grey | hide
    teams: set = field(default_factory=set)
    hide_others: bool = False
    field_types: set = field(default_factory=set)  # field type codes; empty: every location

    @property
    def active(self) -> bool:
        return bool(self.chips or self.teams or self.field_types)

    def chip(self, key) -> str:
        return self.chips.get(key, SHOW)

    def as_dict(self) -> dict:
        return {
            "chips": dict(self.chips),
            "teams": sorted(self.teams),
            "hideOthers": self.hide_others,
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
    state.field_types = {code for code in ",".join(get.getlist("field_type")).split(",") if code}
    return state


def _worst(states) -> str:
    return max(states, key=_ORDER.__getitem__)


def state_of(state: FilterState, discipline, league_id, team_ids) -> str:
    found = [state.chip(f"d:{discipline}"), state.chip(f"l:{league_id}")]
    if state.teams and not (set(team_ids) & state.teams):
        found.append(HIDE if state.hide_others else GREY)
    return _worst(found)


def match_state(state: FilterState, match: dict, leagues: dict) -> str:
    league = leagues[match["league"]]
    teams = [t for t in (match["homeTeam"], match["awayTeam"]) if t]
    return state_of(state, league["discipline"], league["id"], teams)


def event_state(state: FilterState, event: dict, leagues: dict, teams: dict) -> str:
    """``teams``: id -> {"league": id}. An event for the whole competition is always shown."""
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
