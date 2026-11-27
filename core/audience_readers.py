"""Readers over an event's audience: its effective audience, the teams, leagues,
referees and accounts it reaches, and its scope columns."""

from __future__ import annotations

from core.audience import (
    DEFAULT_CONTACTS,
    PEOPLE,
    Directory,
    Recipients,
    empty,
    from_scope,
    resolve,
)


def effective(event, *, people: bool = True) -> dict:
    """The audience of an event: the stored one, else the audience of its scope columns (an
    event written outside the services). ``people=False`` skips the named referees and
    accounts of such an event (a reader of its teams does not need them, nor their queries)."""
    if event.audience:
        return event.audience
    if not event.pk:
        return empty()
    return from_scope(
        disciplines=event.discipline_list,
        leagues=event.leagues.all(),
        teams=event.teams.all(),
        referees=event.staff_referees.all() if people else (),
        users=event.staff_users.all() if people else (),
    )


def people_audience(event) -> dict:
    """The audience of an event as far as people go: its own, else (an event written with scope
    fields only) the referees and accounts it names. The scope fields never meant Everyone for
    people, and reading them needs no team or league rows."""
    if event.audience:
        return event.audience
    if not event.pk:
        return empty()
    a = empty()
    referees = sorted(r.pk for r in event.staff_referees.all())
    if referees:
        a["sections"].append(
            {
                "kind": "referees",
                "discipline": "soccer",
                "all": False,
                "leagues": [],
                "people": referees,
            }
        )
    a["people"] = sorted(u.pk for u in event.staff_users.all())
    return a


def team_ids_in(audience: dict | None, rows, tournament_id=None) -> set:
    """The teams an audience covers, from ``(team id, league id, league type, tournament id)``
    rows (``core.team_events.service._team_rows``). Nothing here queries."""
    a = audience or empty()
    everyone = bool(a.get("everyone"))
    disciplines = set(a.get("disciplines", ()))
    league_ids: set = set()
    team_ids: set = set()
    for sec in a.get("sections", ()):
        if sec.get("kind") != "teams":
            continue
        if sec.get("all"):
            disciplines.add(sec.get("discipline"))
        league_ids |= set(sec.get("leagues", ()))
        team_ids |= set(sec.get("teams", ()))
    found = set()
    for team_id, league_id, league_type, tid in rows:
        if tournament_id is not None and tid != tournament_id:
            continue
        if everyone or team_id in team_ids or league_id in league_ids or league_type in disciplines:
            found.add(team_id)
    return found


def league_ids_in(audience: dict | None, leagues, *, teams_only=False) -> set | None:
    """The leagues an audience names, from the tournament's ``leagues`` (rows with ``pk`` and
    ``league_type``): ``None`` for everyone. A team's own league is added by the caller (it
    needs the team rows). ``teams_only`` leaves out the referee and volunteer sections."""
    a = audience or empty()
    if a.get("everyone"):
        return None
    disciplines = set(a.get("disciplines", ()))
    ids: set = set()
    for sec in a.get("sections", ()):
        if teams_only and sec.get("kind") != "teams":
            continue
        if sec.get("all") and sec.get("discipline"):
            disciplines.add(sec["discipline"])
        ids |= set(sec.get("leagues", ()))
    return ids | {lg.pk for lg in leagues if lg.league_type in disciplines}


def team_leagues_in(audience: dict | None, directory: Directory) -> set:
    return {
        directory.teams[t][0]
        for sec in (audience or empty()).get("sections", ())
        for t in sec.get("teams", ())
        if t in directory.teams
    }


def referee_ids(event_or_audience, directory: Directory | None = None, tournament=None) -> set:
    """The referees an event (or audience) makes busy and tells: the referees it reaches and
    those linked to the accounts it reaches."""
    a, tournament = _audience_and_tournament(event_or_audience, tournament, directory)
    d = directory or Directory(tournament)
    if not _reaches_people(a):
        return set()
    return referee_ids_of(resolve(tournament, a, d, parts=PEOPLE), d)


def user_ids(event_or_audience, directory: Directory | None = None, tournament=None) -> set:
    """The accounts an event (or audience) reaches: named people, role holders, and the accounts
    of the referees and volunteers it reaches."""
    a, tournament = _audience_and_tournament(event_or_audience, tournament, directory)
    d = directory or Directory(tournament)
    if not _reaches_people(a):
        return set()
    return user_ids_of(resolve(tournament, a, d, parts=PEOPLE), d)


def _reaches_people(a: dict) -> bool:
    """Can the audience reach a referee, a volunteer or an account (not only teams)?"""
    wide = not a.get("teams_only") and (a.get("everyone") or a.get("disciplines"))
    return bool(
        wide or a.get("people") or any(sec.get("kind") != "teams" for sec in a.get("sections", ()))
    )


def _audience_and_tournament(event_or_audience, tournament, directory=None):
    if isinstance(event_or_audience, dict):
        return event_or_audience, tournament
    if tournament is None and directory is not None:
        tournament = directory.tournament
    return people_audience(event_or_audience), tournament or event_or_audience.tournament


def named_people(audience: dict | None) -> tuple[set, set]:
    """``(referee ids, user ids)`` the audience names one by one (the record kept in
    ``TeamEvent.staff_referees`` and ``staff_users``)."""
    a = audience or empty()
    referees = {
        r
        for sec in a.get("sections", ())
        if sec.get("kind") == "referees"
        for r in sec.get("people", ())
    }
    return referees, set(a.get("people", ()))


def scope_columns(audience: dict | None, directory: Directory) -> dict:
    """The scope columns an audience is recorded in: ``disciplines`` (codes), ``leagues`` and
    ``teams`` (ids) of the teams part, and the referees and accounts it names. Everyone is the
    empty scope of the old columns."""
    a = audience or empty()
    if a.get("everyone"):
        disciplines, leagues, teams = [], set(), set()
    else:
        wanted = set(a.get("disciplines", ()))
        leagues, teams = set(), set()
        for sec in a.get("sections", ()):
            if sec.get("kind") != "teams":
                continue
            if sec.get("all"):
                wanted.add(sec.get("discipline"))
            leagues |= {i for i in sec.get("leagues", ()) if i in directory.leagues}
            teams |= {i for i in sec.get("teams", ()) if i in directory.teams}
        disciplines = sorted(w for w in wanted if w)
    referees, users = named_people(a)
    return {
        "disciplines": disciplines,
        "league_ids": sorted(leagues),
        "team_ids": sorted(teams),
        "referee_ids": sorted(r for r in referees if r in directory.referees),
        "user_ids": sorted(users),
    }


def for_team(audience: dict | None, team_id: int, league_type: str) -> dict:
    """``audience`` narrowed to one team: its teams part is that team alone (the slot of a "one
    slot per team" batch); the referee and volunteer sections and the named people stay."""
    a = audience or empty()
    contact_groups = [
        sec.get("contacts")
        for sec in a.get("sections", ())
        if sec.get("kind") == "teams" and sec.get("discipline") == league_type
    ]
    if a.get("everyone") or league_type in a.get("disciplines", ()):
        contact_groups.append((a.get("contacts") or {}).get(league_type))
    # Missing contacts means every current kind, as in resolve(); an explicit empty list
    # or subset stays explicit when narrowing the audience to one team.
    if not contact_groups:
        kinds = set(DEFAULT_CONTACTS)
    elif all(group is not None for group in contact_groups):
        kinds = {kind for group in contact_groups for kind in group}
    else:
        kinds = None
    kept = [dict(sec) for sec in a.get("sections", ()) if sec.get("kind") != "teams"]
    return {
        "everyone": False,
        "disciplines": [],
        "sections": [
            {
                "kind": "teams",
                "discipline": league_type,
                "all": False,
                "leagues": [],
                "teams": [team_id],
                **({"contacts": sorted(kinds)} if kinds is not None else {}),
            },
            *kept,
        ],
        "people": list(a.get("people", ())),
    }


def from_scope_ids(
    directory: Directory, *, disciplines=(), leagues=(), teams=(), referees=(), users=()
) -> dict:
    """``from_scope`` for ids (a published snapshot's scope): nothing selected is everyone."""
    disciplines = sorted({d for d in disciplines if d})
    league_ids, team_ids = set(leagues), set(teams)
    audience = empty()
    audience["everyone"] = not (disciplines or league_ids or team_ids)
    audience["disciplines"] = disciplines
    if audience["everyone"] or disciplines:
        audience["teams_only"] = True  # as in ``from_scope``
    by_discipline: dict[str, dict] = {}
    for league_id in league_ids:
        if league_id in directory.leagues:
            league = directory.leagues[league_id]
            by_discipline.setdefault(league.league_type, {"leagues": set(), "teams": set()})[
                "leagues"
            ].add(league_id)
    for team_id in team_ids:
        if team_id in directory.teams:
            league = directory.leagues[directory.teams[team_id][0]]
            by_discipline.setdefault(league.league_type, {"leagues": set(), "teams": set()})[
                "teams"
            ].add(team_id)
    for discipline, parts in sorted(by_discipline.items()):
        if discipline in disciplines:
            continue
        audience["sections"].append(
            {
                "kind": "teams",
                "discipline": discipline,
                "all": False,
                "leagues": sorted(parts["leagues"]),
                "teams": sorted(parts["teams"]),
                "contacts": list(DEFAULT_CONTACTS),
            }
        )
    if referees:
        audience["sections"].append(
            {
                "kind": "referees",
                "discipline": "soccer",
                "all": False,
                "leagues": [],
                "people": sorted(referees),
            }
        )
    audience["people"] = sorted(users)
    return audience


def with_seats(event, audience: dict) -> dict:
    """``audience`` (as published) plus the people seated on ``event`` now: seats are staff
    information kept out of the snapshot (``TeamEvent.publish_snapshot``), but whoever runs an
    item has it on their schedule and feed and is told about it."""
    keys = event.seat_keys() if hasattr(event, "seat_keys") else []
    if not keys:
        return audience
    from core.people.audience import with_people

    return with_people(audience, keys)


def seen(event, directory: Directory) -> dict:
    """The audience as people saw it at the last Publish: the snapshot's audience, else the
    audience of its scope and people (a snapshot from before the audience existed), else the
    event's own audience (never published). The people seated on it now are always in."""
    snap = event.published_snapshot
    if snap is None:
        return effective(event)
    if snap.get("audience"):
        return with_seats(event, snap["audience"])
    scope, people = snap.get("scope") or {}, snap.get("people") or {}
    return with_seats(
        event,
        from_scope_ids(
            directory,
            disciplines=scope.get("disciplines", ()),
            leagues=scope.get("leagues", ()),
            teams=scope.get("teams", ()),
            referees=people.get("referees", ()),
            users=people.get("users", ()),
        ),
    )


def referee_ids_of(recipients: Recipients, directory: Directory) -> set:
    """``referee_ids`` of an already resolved audience."""
    found = set(recipients.referees)
    if recipients.users or recipients.volunteers:
        users = set(recipients.users) | {
            directory.volunteers[v]["user_id"] for v in recipients.volunteers
        }
        users.discard(None)
        found |= {pk for pk, row in directory.referees.items() if row["user_id"] in users}
    return found


def user_ids_of(recipients: Recipients, directory: Directory) -> set:
    """``user_ids`` of an already resolved audience."""
    ids = set(recipients.users)
    if recipients.referees:
        ids |= {directory.referees[x]["user_id"] for x in recipients.referees}
    if recipients.volunteers:
        ids |= {directory.volunteers[x]["user_id"] for x in recipients.volunteers}
    ids.discard(None)
    return ids
