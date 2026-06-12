"""Typed parse of a RawFeed so the rest of the importer never touches the
CatiGoal wire format."""

import datetime
import zoneinfo
from dataclasses import dataclass

from .client import CatigoalError


def _validate_values(mp):
    """Reject bad-but-present value-shaped fields at the parse boundary so the
    committer's later datetime/duration/timezone parsing can't raise an
    uncaught ValueError/ZoneInfoNotFoundError (a 500 in the web confirm flow)."""
    tz = mp.get("tournament_publishing_timezone")
    if tz:
        try:
            zoneinfo.ZoneInfo(tz)
        except (zoneinfo.ZoneInfoNotFoundError, ValueError) as exc:
            raise CatigoalError(f"Feed timezone {tz!r} is not a valid IANA zone.") from exc
    for m in mp.get("matches", []):
        start = m.get("start")
        if start:
            try:
                datetime.datetime.fromisoformat(start)
            except (ValueError, TypeError) as exc:
                raise CatigoalError(
                    f"Match {m.get('number')} has an invalid start {start!r}."
                ) from exc
        duration = m.get("duration")
        if duration:
            try:
                _h, _m, _s = (int(x) for x in str(duration).split(":"))
            except (ValueError, TypeError) as exc:
                raise CatigoalError(
                    f"Match {m.get('number')} has an invalid duration {duration!r}."
                ) from exc


@dataclass(frozen=True)
class TournamentMeta:
    slug: str
    name: str
    abbrev: str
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
    points1: int | None
    points2: int | None
    team1_id: int | None
    team2_id: int | None
    referees: tuple  # tuple of (first_name, last_name)
    last_published: str


@dataclass(frozen=True)
class FeedDTO:
    meta: TournamentMeta
    leagues: list
    matches: list
    teams: dict  # catigoal_id -> TeamDTO


def parse_feed(raw):
    """Parse a RawFeed into typed DTOs, raising CatigoalError (not a bare
    KeyError/TypeError) when the feed is missing required fields or has an
    unexpected shape — so callers' ``except CatigoalError`` covers a malformed
    or partial upstream payload instead of surfacing a 500."""
    try:
        return _parse_feed(raw)
    except (KeyError, TypeError, AttributeError) as exc:
        raise CatigoalError(
            f"Malformed CatiGoal feed for {raw.slug!r}: missing or invalid field ({exc})."
        ) from exc


def _parse_feed(raw):
    mp = raw.matches_payload
    _validate_values(mp)
    meta = TournamentMeta(
        slug=raw.slug,
        name=mp.get("tournament_name", raw.slug),
        abbrev=mp.get("tournament_abbrev", raw.slug),
        timezone=mp.get("tournament_publishing_timezone"),  # absent -> None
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

    teams = {}
    matches = []
    for m in mp.get("matches", []):
        for k in ("team1", "team2"):
            t = m.get(k)
            if t and t["id"] not in teams:
                teams[t["id"]] = TeamDTO(
                    catigoal_id=t["id"],
                    name=t["name"],
                    affiliation=t.get("affiliation") or "",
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
                points1=m.get("points1"),
                points2=m.get("points2"),
                team1_id=(m["team1"] or {}).get("id") if m.get("team1") else None,
                team2_id=(m["team2"] or {}).get("id") if m.get("team2") else None,
                referees=tuple((r["first_name"], r["last_name"]) for r in m.get("referees", [])),
                last_published=m["last_published"],
            )
        )

    return FeedDTO(meta=meta, leagues=leagues, matches=matches, teams=teams)
