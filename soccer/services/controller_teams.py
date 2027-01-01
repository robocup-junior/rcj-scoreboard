"""What the game controllers call the teams (``docs/game-controllers.md`` § 2).

The scoreboard has the list of teams. A controller sends what its program calls one of them, once
an operator has said so on one machine, and the other machines read it here.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from django.db import transaction
from django.db.models import Q, Value
from django.db.models.functions import Lower

from core.activity.audit import audit_context
from core.models import League, Team
from soccer.models import ControllerTeam, LiveFeedToken
from soccer.services.live_feed import MAX_SOURCE, NoMatch, OutsideToken, text, unstorable, whole

MAX_EXTRA = 2048
MAX_EXTRA_KEYS = 20
_EXTRA_KEY = re.compile(r"[a-z0-9_]{1,40}")


class Differs(Exception):
    """The team has another name or number already: ``args[0]``, a ``ControllerTeam``."""


class Taken(Exception):
    """Another team has the name or number: ``args[0]``, that ``Team``."""


@dataclass
class Said:
    controller: str
    #: Only what the body has: ``name``, ``number``, ``extra``.
    values: dict = field(default_factory=dict)
    replace: bool = False


def _is_extra(value) -> bool:
    def plain(item):
        return item is None or isinstance(item, str | int | float)

    return (
        isinstance(value, dict)
        and len(value) <= MAX_EXTRA_KEYS
        and all(_EXTRA_KEY.fullmatch(key) for key in value)
        and all(plain(v) or (isinstance(v, list) and all(map(plain, v))) for v in value.values())
        and len(json.dumps(value).encode()) <= MAX_EXTRA
    )


def parse(raw) -> tuple[Said | None, dict]:
    """``(said, {})`` for a valid body, else ``(None, errors)``."""
    if not isinstance(raw, dict) or unstorable(raw):
        return None, {"__all__": ["malformed body"]}
    errors, values = {}, {}
    controller = text(raw.get("controller"), required=True, limit=MAX_SOURCE)
    if controller is None:
        errors["controller"] = [f"required, at most {MAX_SOURCE} characters"]
    name = text(raw.get("name"), limit=ControllerTeam.MAX_NAME)
    if name is None:
        errors["name"] = [f"must be text of at most {ControllerTeam.MAX_NAME} characters"]
    elif name:
        values["name"] = name
    if raw.get("number") is not None:
        values["number"] = whole(raw["number"], maximum=ControllerTeam.MAX_NUMBER)
        if values["number"] is None:
            errors["number"] = [f"must be a whole number from 0 to {ControllerTeam.MAX_NUMBER}"]
    if not values and not errors:
        errors["name"] = ["needs a name, a number or both"]
    if raw.get("extra"):
        values["extra"] = raw["extra"]
        if not _is_extra(raw["extra"]):
            errors["extra"] = [
                f"must be an object of at most {MAX_EXTRA_KEYS} plain values and {MAX_EXTRA} bytes"
            ]
    replace = raw.get("replace", False)
    if not isinstance(replace, bool):
        errors["replace"] = ["must be true or false"]
    return (None, errors) if errors else (Said(controller, values, replace), {})


def _teams(token: LiveFeedToken):
    return Team.objects.filter(
        league__tournament=token.tournament, league__league_type=League.Type.SOCCER
    ).select_related("league")


def as_json(row: ControllerTeam | None) -> dict | None:
    return row and {"name": row.name or None, "number": row.number, "extra": row.extra}


def listed(token: LiveFeedToken, controller: str) -> list[dict]:
    """Every team of the token's leagues, with what ``controller`` calls it."""
    teams = _teams(token)
    if token.league_id is not None:
        teams = teams.filter(league=token.league_id)
    known = {
        row.team_id: row
        for row in ControllerTeam.objects.filter(
            controller=controller, league__tournament=token.tournament
        )
    }
    return [
        {
            "id": team.pk,
            "league": team.league.abbrev,
            "name": team.name,
            "controller_team": as_json(known.get(team.pk)),
        }
        for team in teams.order_by("league__order", "league", "name", "pk")
    ]


def save(token: LiveFeedToken, team_id: int, said: Said) -> ControllerTeam:
    """Keep what the program calls the team. Only an operator (``replace``) changes a value that
    is there, so two machines do not overwrite each other in turns.

    Raises ``NoMatch`` (404), ``OutsideToken`` (403), ``Differs`` or ``Taken`` (409).
    """
    team = _teams(token).filter(pk=team_id).first()
    if team is None:
        raise NoMatch
    if token.league_id not in (None, team.league_id):
        raise OutsideToken("this team is in another league than the token's")
    marker = {"source": "live_feed", "live_feed": {"token": token.pk}}
    with transaction.atomic(), audit_context(actor=token.created_by, additional_data=marker):
        # One at a time in a league: two machines may name two teams the same.
        League.objects.select_for_update(no_key=True).filter(pk=team.league_id).first()
        rows = ControllerTeam.objects.filter(controller=said.controller, league=team.league_id)
        row = rows.filter(team=team).first() or ControllerTeam(
            controller=said.controller, league=team.league, team=team
        )
        if not said.replace and any(_differs(row, *item) for item in said.values.items()):
            raise Differs(row)
        for other in _holders(rows.exclude(team=team), said.values):
            if not said.replace:
                raise Taken(other.team)
            _take_from(other, said.values)
        # In another case only, it is the same name.
        new = {
            key: value
            for key, value in said.values.items()
            if getattr(row, key) != value and (said.replace or getattr(row, key) in ("", None, {}))
        }
        if new:
            for key, value in new.items():
                setattr(row, key, value)
            row.save()
    return row


def _differs(row, key, value) -> bool:
    known = getattr(row, key)
    if known in ("", None, {}):
        return False
    return known.lower() != value.lower() if key == "name" else known != value


def _holders(rows, values):
    same = Q()
    if "name" in values:
        same |= Q(low=Lower(Value(values["name"])))
    if "number" in values:
        same |= Q(number=values["number"])
    return list(rows.annotate(low=Lower("name")).filter(same).select_related("team"))


def _take_from(other, values):
    if other.number == values.get("number"):
        other.number = None
    if other.name.lower() == values.get("name", "").lower():
        other.name = ""
    if other.name or other.number is not None:
        other.save()
    else:
        other.delete()
