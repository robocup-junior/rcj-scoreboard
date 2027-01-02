"""Typed parse of a RawFeed so the rest of the importer never touches the wire format."""

import datetime
import zoneinfo
from dataclasses import dataclass

from django.utils.translation import gettext as _

from soccer.catigoal.client import CatigoalError


def parse_duration(value):
    """``"H:MM:SS"`` -> timedelta (None when empty)."""
    if not value:
        return None
    hours, minutes, seconds = (int(x) for x in value.split(":"))
    return datetime.timedelta(hours=hours, minutes=minutes, seconds=seconds)


def _validate_values(mp):
    """Reject bad timezone/start/duration values here so the committer cannot 500 on them."""
    tz = mp.get("tournament_publishing_timezone")
    if tz:
        try:
            zoneinfo.ZoneInfo(tz)
        except (zoneinfo.ZoneInfoNotFoundError, ValueError) as exc:
            raise CatigoalError(
                _("Feed timezone %(zone)s is not a valid IANA zone.") % {"zone": repr(tz)}
            ) from exc
    for m in mp.get("matches", []):
        for field, parse in (
            ("start", datetime.datetime.fromisoformat),
            ("duration", parse_duration),
        ):
            value = m.get(field)
            try:
                if value:
                    parse(value)
            except (ValueError, TypeError) as exc:
                raise CatigoalError(
                    _("Match %(number)s has an invalid %(field)s %(value)s.")
                    % {"number": m.get("number"), "field": field, "value": repr(value)}
                ) from exc


@dataclass(frozen=True)
class TournamentMeta:
    slug: str
    name: str
    timezone: str | None  # None when the feed omits it (host supplies)
    header_type: str
    source_url: str


@dataclass(frozen=True)
class LeagueDTO:
    abbrev: str
    name: str
    stage_names: tuple  # ordered league_stage names from the feed


@dataclass(frozen=True)
class TeamDTO:
    catigoal_id: int
    name: str
    affiliation: str
    league_name: str


@dataclass(frozen=True)
class MatchDTO:
    number: int
    league_name: str
    league_stage: str
    group_name: str | None
    start: str | None
    duration: str | None
    pitch: str | None
    goals1: int | None
    goals2: int | None
    team1_id: int | None
    team2_id: int | None
    referees: tuple  # (first_name, last_name) tuples
    last_published: str


@dataclass(frozen=True)
class FeedDTO:
    meta: TournamentMeta
    leagues: list
    matches: list
    teams: dict  # catigoal_id -> TeamDTO


def parse_feed(raw):
    """Parse a RawFeed into DTOs; any missing or odd field raises CatigoalError."""
    try:
        return _parse_feed(raw)
    except (KeyError, TypeError, AttributeError) as exc:
        raise CatigoalError(
            _("Malformed CatiGoal feed for %(slug)s: missing or invalid field (%(problem)s).")
            % {"slug": repr(raw.slug), "problem": exc}
        ) from exc


def _parse_feed(raw):
    mp = raw.matches_payload
    _validate_values(mp)
    meta = TournamentMeta(
        slug=raw.slug,
        name=mp.get("tournament_name", raw.slug),
        timezone=mp.get("tournament_publishing_timezone"),
        header_type=mp.get("tournament_header_type", ""),
        source_url=f"{raw.base_url}/rest/v1/{raw.slug}/",
    )
    leagues = [
        LeagueDTO(
            abbrev=lg["abbrev"],
            name=lg["name"],
            stage_names=tuple(s["name"] for s in lg.get("league_stages", [])),
        )
        for lg in raw.leagues_payload.get("leagues", [])
    ]

    teams, matches = {}, []
    for m in mp.get("matches", []):
        team1, team2 = m.get("team1") or {}, m.get("team2") or {}
        for team in (team1, team2):
            if team and team["id"] not in teams:
                teams[team["id"]] = TeamDTO(
                    catigoal_id=team["id"],
                    name=team["name"],
                    affiliation=team.get("affiliation") or "",
                    league_name=m["league"],
                )
        matches.append(
            MatchDTO(
                number=m["number"],
                league_name=m["league"],
                league_stage=m["league_stage"],
                group_name=m.get("group_name"),
                start=m.get("start"),
                duration=m.get("duration"),
                pitch=m.get("pitch"),
                goals1=m.get("goals1"),
                goals2=m.get("goals2"),
                team1_id=team1.get("id"),
                team2_id=team2.get("id"),
                referees=tuple((r["first_name"], r["last_name"]) for r in m.get("referees", [])),
                last_published=m["last_published"],
            )
        )
    return FeedDTO(meta=meta, leagues=leagues, matches=matches, teams=teams)
