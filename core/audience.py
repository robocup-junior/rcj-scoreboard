"""The audience of an item: who an event or a mail is for.

``Audience`` is the one object every "who is it for" works with. The database holds its JSON
(``TeamEvent.audience``, a mail's recipient rule; ``EventCategory.default_who`` is the same
without ids), read with ``Audience.from_json`` and written with ``to_json``::

    {"everyone": false,
     "disciplines": ["soccer"],                # whole disciplines: all three sections of each
     "sections": [
       {"kind": "teams", "discipline": "soccer", "all": false, "leagues": [1], "teams": [55],
        "contacts": ["member", "mentor"]},
       {"kind": "referees", "discipline": "soccer", "all": false, "leagues": [1, 2]},
       {"kind": "volunteers", "discipline": "soccer", "all": true, "leagues": []},
       {"kind": "volunteers", "discipline": null, "all": true}],      # general volunteers
     "people": [user ids]}                      # "Additionally include these people"

Optional ``"contacts": {discipline: [kinds]}`` says which team contacts a whole discipline (or
Everyone) tells; the default is all of them.

Optional ``"teams_only": true`` marks an audience made of scope columns (``Audience.of_scope``):
there, nothing selected means every team and a discipline means its teams, never its referees and
volunteers. The tree shows such an audience as the teams headings, so a save from the tree keeps
what it showed.

``TeamEvent.audience`` is the source of who an event is for. The scope columns (disciplines,
leagues, teams, staff referees, staff users) are written from it when the event is saved and stay
as the record of who it named. An event without an audience (written outside the services) reads
the audience of its columns: ``effective`` and ``people_reached`` know that rule, ``seen`` gives
the audience as last published.

The value encoding of the tree, a pick list where every heading is a value (``from_values`` /
``to_values``)::

    everyone           d:<discipline>          s:<kind>:<discipline>   (kind: teams, referees, volunteers)
    l:<kind>:<league>  t:<team>   r:<referee>  v:<volunteer>   u:<user>
    c:<discipline>:<contact kind>              g:volunteers (general volunteers)

Nothing here writes. The choices of the tree and its live preview are in
``core.audience_choices``.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field, replace
from functools import cached_property

from core.roles import Sport
from core.text import counted

DEFAULT_CONTACTS = ("member", "mentor")
SECTIONS = ("teams", "referees", "volunteers")


@dataclass(frozen=True)
class Section:
    """One heading of an audience. ``None`` for a list means that the stored section does not
    have it: an unlisted ``contacts`` tells every contact kind, the others name nobody."""

    kind: str
    #: ``None``: the general volunteers, whose role belongs to no league.
    discipline: str | None
    all: bool = False
    people: tuple | None = None
    leagues: tuple | None = None
    teams: tuple | None = None
    contacts: tuple | None = None

    @classmethod
    def from_json(cls, data: dict) -> Section:
        lists = {
            name: tuple(data[name])
            for name in ("people", "leagues", "teams", "contacts")
            if data.get(name) is not None
        }
        return cls(data.get("kind"), data.get("discipline"), bool(data.get("all")), **lists)

    def to_json(self) -> dict:
        return {
            name: list(value) if isinstance(value, tuple) else value
            for name, value in vars(self).items()
            if value is not None or name == "discipline"
        }

    @property
    def is_empty(self) -> bool:
        return not (self.all or self.leagues or self.teams or self.people)

    def covers(self, directory: Directory) -> set:
        """The ids of the leagues it stands for; ``{None}`` for the roles with no league."""
        if not self.all:
            return {i for i in self.leagues or () if i in directory.leagues}
        if self.discipline is None:
            return {None}
        return {lg.pk for lg in directory.by_discipline.get(self.discipline, ())}


@dataclass(frozen=True)
class Audience:
    """Who an item is for (see the module docstring). The empty one is nobody."""

    everyone: bool = False
    disciplines: tuple = ()
    sections: tuple[Section, ...] = ()
    people: tuple = ()
    contacts: dict = field(default_factory=dict)
    teams_only: bool = False

    # --- The stored JSON ---------------------------------------------------------------

    @classmethod
    def from_json(cls, data: dict | None) -> Audience:
        data = data or {}
        return cls(
            everyone=bool(data.get("everyone")),
            disciplines=tuple(data.get("disciplines") or ()),
            sections=tuple(Section.from_json(sec) for sec in data.get("sections") or ()),
            people=tuple(data.get("people") or ()),
            contacts={d: tuple(kinds) for d, kinds in (data.get("contacts") or {}).items()},
            teams_only=bool(data.get("teams_only")),
        )

    def to_json(self) -> dict:
        out = {
            "everyone": self.everyone,
            "disciplines": list(self.disciplines),
            "sections": [sec.to_json() for sec in self.sections],
            "people": list(self.people),
        }
        if self.contacts:
            out["contacts"] = {d: list(kinds) for d, kinds in self.contacts.items()}
        if self.teams_only:
            out["teams_only"] = True
        return out

    # --- Other ways to say it ----------------------------------------------------------

    @classmethod
    def of_scope(
        cls,
        *,
        disciplines=(),
        leagues: dict | None = None,
        teams: dict | None = None,
        referees=(),
        users=(),
    ) -> Audience:
        """The audience of scope columns: nothing selected is every team. ``leagues`` and
        ``teams`` are ``{id: discipline}``, with ``None`` for a row that is gone: it is left out
        but still keeps the scope from being Everyone. ``referees`` and ``users`` are ids."""
        leagues, teams = leagues or {}, teams or {}
        whole = {d for d in disciplines if d}
        everyone = not (whole or leagues or teams)
        sections = [
            Section(
                "teams",
                discipline,
                leagues=tuple(sorted(i for i, d in leagues.items() if d == discipline)),
                teams=tuple(sorted(i for i, d in teams.items() if d == discipline)),
                contacts=DEFAULT_CONTACTS,
            )
            for discipline in sorted({*leagues.values(), *teams.values()} - whole - {None})
        ]
        if referees:
            sections.append(
                Section("referees", "soccer", people=tuple(sorted(referees)), leagues=())
            )
        return cls(
            everyone=everyone,
            disciplines=tuple(sorted(whole)),
            sections=tuple(sections),
            people=tuple(sorted(users)),
            teams_only=bool(everyone or whole),
        )

    @classmethod
    def from_values(cls, values, directory: Directory, unknown: list | None = None) -> Audience:
        """The audience of the tree's ticked values. Unknown or malformed values are dropped
        (and added to ``unknown``), and so is a league, team, referee or volunteer that is not
        in ``directory``: one of another tournament."""
        d = directory
        everyone, whole, people = False, set(), set()
        picked: dict[tuple, dict] = {}
        contacts: dict[str, set] = {}

        def sec(kind, discipline):
            return picked.setdefault(
                (kind, discipline),
                {"all": False, "leagues": set(), "teams": set(), "people": set()},
            )

        for value in dict.fromkeys(str(v) for v in values or ()):
            parts = value.split(":")
            try:
                number = int(parts[-1])
            except ValueError:
                number = None
            match parts:
                case ["everyone"]:
                    everyone = True
                case ["g", "volunteers"]:
                    sec("volunteers", None)["all"] = True
                case ["d", discipline] if discipline in Sport.values:
                    whole.add(discipline)
                case ["s", kind, discipline] if kind in SECTIONS and discipline in d.by_discipline:
                    sec(kind, discipline)["all"] = True
                case ["l", kind, _] if kind in SECTIONS and number in d.leagues:
                    sec(kind, d.leagues[number].league_type)["leagues"].add(number)
                case ["t", _] if number in d.teams:
                    sec("teams", d.discipline_of_team(number))["teams"].add(number)
                case ["r", _] if number in d.referees:
                    sec("referees", "soccer")["people"].add(number)
                case ["v", _] if number in d.volunteers:
                    sec("volunteers", None)["people"].add(number)
                case ["c", discipline, kind] if (
                    kind in d.contact_kinds and discipline in Sport.values
                ):
                    contacts.setdefault(discipline, set()).add(kind)
                case ["u", _] if number in d.accounts:
                    people.add(number)
                case _ if unknown is not None:
                    unknown.append(value)

        def told(discipline):
            # Every kind unless the tree says otherwise: no c: value at all is the default.
            ticked = contacts.get(discipline)
            return tuple(k for k in d.contact_kinds if ticked is None or k in ticked)

        sections = []
        for (kind, discipline), found in sorted(
            picked.items(), key=lambda item: (item[0][0], item[0][1] or "")
        ):
            if not any(found.values()):
                continue
            teams, general = kind == "teams", discipline is None
            sections.append(
                Section(
                    kind,
                    discipline,
                    all=found["all"],
                    people=None
                    if teams or (general and not found["people"])
                    else tuple(sorted(found["people"])),
                    leagues=None if general else tuple(sorted(found["leagues"])),
                    teams=tuple(sorted(found["teams"])) if teams else None,
                    contacts=told(discipline) if teams else None,
                )
            )
        return cls(
            everyone=everyone,
            disciplines=tuple(sorted(whole)),
            sections=tuple(sections),
            people=tuple(sorted(people)),
            contacts={
                discipline: told(discipline)
                for discipline in contacts
                if (discipline in whole or (everyone and discipline in d.by_discipline))
                and told(discipline) != d.contact_kinds
            },
        )

    def to_values(self, disciplines=None) -> list[str]:
        """The tree's ticked values. ``disciplines``, the tournament's, narrows the teams
        headings of a ``teams_only`` Everyone."""
        out: list[str] = []
        if self.teams_only:
            every = [d for d in Sport.values if disciplines is None or d in disciplines]
            out += [f"s:teams:{d}" for d in (every if self.everyone else self.disciplines)]
        else:
            if self.everyone:
                out.append("everyone")
            out += [f"d:{d}" for d in self.disciplines]
        contacts = dict(self.contacts)
        for sec in self.sections:
            if sec.all:
                general = sec.discipline is None
                out.append("g:volunteers" if general else f"s:{sec.kind}:{sec.discipline}")
            out += [f"l:{sec.kind}:{lg}" for lg in sec.leagues or ()]
            if sec.kind == "teams":
                out += [f"t:{t}" for t in sec.teams or ()]
                told = DEFAULT_CONTACTS if sec.contacts is None else sec.contacts
                contacts.setdefault(sec.discipline, told)
            else:
                out += [f"{sec.kind[0]}:{p}" for p in sec.people or ()]
        for discipline, kinds in sorted(contacts.items()):
            out += [f"c:{discipline}:{k}" for k in kinds]
        out += [f"u:{u}" for u in self.people]
        return list(dict.fromkeys(out))

    @classmethod
    def from_who(cls, ticks) -> Audience:
        """The audience of the category page's ticks, without ids: every team of every discipline
        for the contacts ticked, all referees, all volunteers (and the general ones)."""
        sections = []
        told = tuple(k for k, tick in (("member", "teams"), ("mentor", "mentors")) if tick in ticks)
        if told:
            sections += [
                Section("teams", d, all=True, leagues=(), teams=(), contacts=told)
                for d in Sport.values
            ]
        if "referees" in ticks:
            sections.append(Section("referees", "soccer", all=True))
        if "volunteers" in ticks:
            sections += [Section("volunteers", d, all=True) for d in (*Sport.values, None)]
        return cls(sections=tuple(sections))

    def to_who(self) -> list[str]:
        """The category page's ticks (the inverse of ``from_who``)."""
        whole = [sec for sec in self.sections if sec.all]
        reached = {sec.kind for sec in whole if sec.kind != "teams"}
        for sec in whole:
            if sec.kind == "teams":
                reached.update(DEFAULT_CONTACTS if sec.contacts is None else sec.contacts)
        ticks = {"member": "teams", "mentor": "mentors"}
        order = (*DEFAULT_CONTACTS, "referees", "volunteers")
        return [ticks.get(key, key) for key in order if key in reached]

    # --- What it names -----------------------------------------------------------------

    @property
    def is_empty(self) -> bool:
        return not (self.everyone or self.disciplines or self.sections or self.people)

    @property
    def teams(self) -> set:
        """The teams picked one by one."""
        return {t for sec in self.sections for t in sec.teams or ()}

    @property
    def referees(self) -> set:
        """The referees picked one by one."""
        return {r for sec in self.sections if sec.kind == "referees" for r in sec.people or ()}

    def groups(self, kinds=SECTIONS) -> tuple[set, set]:
        """``(disciplines, league ids)`` that its sections of ``kinds`` and its whole disciplines
        name. Everyone names none."""
        disciplines, leagues = set(self.disciplines), set()
        for sec in self.sections:
            if sec.kind in kinds:
                leagues.update(sec.leagues or ())
                if sec.all and sec.discipline:
                    disciplines.add(sec.discipline)
        return disciplines, leagues

    def league_ids(self, leagues, kinds=SECTIONS) -> set | None:
        """The leagues it names, from the tournament's ``leagues``: ``None`` for everyone. The
        leagues of single teams are added by the caller (that needs the team rows)."""
        if self.everyone:
            return None
        disciplines, ids = self.groups(kinds)
        return ids | {lg.pk for lg in leagues if lg.league_type in disciplines}

    def team_ids(self, rows) -> set:
        """The teams it covers, from the tournament's ``(team id, league id, discipline, ...)``
        rows. Nothing here queries."""
        disciplines, leagues = self.groups(("teams",))
        teams = self.teams
        return {
            team_id
            for team_id, league_id, discipline, *_ in rows
            if self.everyone
            or team_id in teams
            or league_id in leagues
            or discipline in disciplines
        }

    def columns(self, directory: Directory) -> dict:
        """The scope columns it is recorded in: ``disciplines`` (codes), ``league_ids`` and
        ``team_ids`` of the teams part, and the referees and accounts it names. Everyone is the
        empty scope."""
        disciplines, leagues, teams = set(), set(), set()
        if not self.everyone:
            disciplines, leagues = self.groups(("teams",))
            teams = self.teams
        return {
            "disciplines": sorted(disciplines),
            "league_ids": sorted(i for i in leagues if i in directory.leagues),
            "team_ids": sorted(i for i in teams if i in directory.teams),
            "referee_ids": sorted(i for i in self.referees if i in directory.referees),
            "user_ids": sorted(set(self.people)),
        }

    # --- Changed copies ----------------------------------------------------------------

    def narrowed_to(self, team) -> Audience:
        """Its teams part narrowed to ``team`` alone (the slot of a "one slot per team" batch);
        the referee and volunteer sections and the named people stay."""
        discipline = team.league.league_type
        told = [
            sec.contacts
            for sec in self.sections
            if sec.kind == "teams" and sec.discipline == discipline
        ]
        if self.everyone or discipline in self.disciplines:
            told.append(self.contacts.get(discipline))
        # Unlisted contacts are every kind there is, as in ``reached``; an explicit list, also an
        # empty one, stays explicit.
        if not told:
            contacts = DEFAULT_CONTACTS
        elif None in told:
            contacts = None
        else:
            contacts = tuple(sorted({kind for kinds in told for kind in kinds}))
        own = Section("teams", discipline, leagues=(), teams=(team.pk,), contacts=contacts)
        kept = [sec for sec in self.sections if sec.kind != "teams"]
        return Audience(sections=(own, *kept), people=self.people)

    def with_people(self, keys) -> Audience:
        """It, naming the people of ``keys`` (``SeatPerson.key``) too: whoever runs an item is
        told about it and has it on their schedule."""
        users, referees = _split_keys(keys)
        sections = list(self.sections)
        if referees:
            at = next((i for i, sec in enumerate(sections) if sec.kind == "referees"), None)
            if at is None:
                at = len(sections)
                sections.append(Section("referees", "soccer", leagues=()))
            named = referees.union(sections[at].people or ())
            sections[at] = replace(sections[at], people=tuple(sorted(named)))
        people = tuple(sorted(users.union(self.people)))
        return replace(self, sections=tuple(sections), people=people)

    def without_people(self, keys) -> Audience:
        """It without the people of ``keys`` (the item's seated people, edited in their own
        rows); a referee section left naming nobody goes."""
        users, referees = _split_keys(keys)
        sections = []
        for sec in self.sections:
            if sec.kind == "referees" and sec.people is not None:
                sec = replace(sec, people=tuple(r for r in sec.people if r not in referees))
                if sec.is_empty:
                    continue
            sections.append(sec)
        people = tuple(u for u in self.people if u not in users)
        return replace(self, sections=tuple(sections), people=people)

    # --- Who it reaches ----------------------------------------------------------------

    def reached(self, directory: Directory) -> Recipients:
        """The people it reaches. Opt-in rules are the notifier's, not this module's."""
        return self._reached(directory, SECTIONS)

    def people_reached(self, directory: Directory) -> Recipients:
        """``reached`` without the teams and their contacts: who it keeps busy. An audience of
        teams only costs no query."""
        return self._reached(directory, ("referees", "volunteers"))

    def _reached(self, directory: Directory, kinds) -> Recipients:
        d = directory
        out = Recipients(d, users=set(self.people))
        for sec in self._expanded(d, kinds):
            leagues = sec.covers(d)
            named = sec.people or ()
            if sec.kind == "teams":
                teams = {t for t, (league_id, _) in d.teams.items() if league_id in leagues} | {
                    t for t in sec.teams or () if t in d.teams
                }
                out.teams |= teams
                told = set(d.contact_kinds)
                if sec.contacts is not None:
                    told &= set(sec.contacts)
                for team_id in teams:
                    out.team_kinds.setdefault(team_id, set()).update(told)
                    for email, kind in d.contacts.get(team_id, ()):
                        if kind in told:
                            out.contacts[kind].add((team_id, email))
            elif sec.kind == "referees":
                out.referees.update(r for r in named if r in d.referees)
                out.referees.update(
                    r
                    for r, eligible in d.referee_leagues.items()
                    if eligible & leagues and d.referees[r]["active"]
                )
            else:
                out.volunteers.update(v for v in named if v in d.volunteers)
                out.volunteers.update(
                    v for v, roles in d.volunteer_leagues.items() if roles & leagues
                )
                if sec.all and sec.discipline:
                    out.users |= d.grants.get(sec.discipline, set())
        return out

    def _expanded(self, directory: Directory, kinds):
        """Its sections of ``kinds``, with Everyone and the whole disciplines as sections that
        cover everything of theirs."""
        yield from (sec for sec in self.sections if sec.kind in kinds)
        whole = [kind for kind in kinds if kind == "teams" or not self.teams_only]
        if not whole or not (self.everyone or self.disciplines):
            return
        if self.everyone and "volunteers" in whole:
            yield Section("volunteers", None, all=True)
        for discipline in sorted(directory.by_discipline):
            if self.everyone or discipline in self.disciplines:
                for kind in whole:
                    told = self.contacts.get(discipline)
                    yield Section(kind, discipline, all=True, contacts=told)


def _split_keys(keys) -> tuple[set, set]:
    """``(account ids, referee ids)`` of person keys."""
    from core.people.service import split_key

    found = [split for key in keys if (split := split_key(key))]
    return {i for kind, i in found if kind == "user"}, {i for kind, i in found if kind != "user"}


@dataclass
class Recipients:
    """Who an audience reaches, as ids of ``directory``."""

    directory: Directory
    teams: set = field(default_factory=set)
    #: ``{team id: {contact kinds told}}``: what the sections that reach a team tell of it.
    team_kinds: dict = field(default_factory=dict)
    #: ``{kind: {(team id, email)}}``
    contacts: dict = field(
        default_factory=lambda: defaultdict(set, {"member": set(), "mentor": set()})
    )
    referees: set = field(default_factory=set)
    volunteers: set = field(default_factory=set)
    users: set = field(default_factory=set)

    @property
    def referee_ids(self) -> set:
        """The referees reached and those linked to an account reached: whom it makes busy."""
        found = set(self.referees)
        if self.users or self.volunteers:
            users = self.users | {self.directory.volunteers[v]["user_id"] for v in self.volunteers}
            users.discard(None)
            found |= {pk for pk, r in self.directory.referees.items() if r["user_id"] in users}
        return found

    @property
    def user_ids(self) -> set:
        """The accounts reached: named people, role holders, and the accounts of the referees
        and volunteers reached."""
        ids = {self.directory.referees[r]["user_id"] for r in self.referees}
        ids |= {self.directory.volunteers[v]["user_id"] for v in self.volunteers}
        return (ids | self.users) - {None}

    @property
    def counts(self) -> dict:
        #: Every kind of contact reached, by key: ``{key: distinct addresses}``.
        by_kind = {kind: len({e for _, e in found}) for kind, found in self.contacts.items()}
        volunteers = {self.directory.volunteers[v]["email"] or f"#{v}" for v in self.volunteers}
        return {
            "teams": len(self.teams),
            "members": by_kind["member"],
            "mentors": by_kind["mentor"],
            "by_kind": by_kind,
            "referees": len(self.referees),
            "volunteers": len(volunteers),  # distinct people
            "people": len(self.users),
        }

    @property
    def lines(self) -> list[str]:
        """The live list "This will notify: ...": one line per kind of recipient."""
        c = self.counts
        lines = []
        if c["teams"]:
            told = [counted(c["members"], "member"), counted(c["mentors"], "mentor")]
            for kind, n in c["by_kind"].items():
                if n and kind not in DEFAULT_CONTACTS:
                    name = self.directory.contact_names.get(kind, kind).lower()
                    told.append(counted(n, f"{name} contact"))
            lines.append(f"{counted(c['teams'], 'team')} ({', '.join(told)})")
        if c["referees"]:
            lines.append(counted(c["referees"], "referee"))
        if c["volunteers"]:
            lines.append(counted(c["volunteers"], "volunteer"))
        if c["people"]:
            who = "person or role holder" if c["people"] == 1 else "people or role holders"
            lines.append(f"{c['people']} named {who}")
        return lines


class Directory:
    """The people and groups of one tournament, read once and shared by every audience
    of a page or a notification pass: an event list costs the same queries as one event."""

    def __init__(self, tournament):
        self.tournament = tournament

    @cached_property
    def by_discipline(self) -> dict[str, list]:
        """``{discipline: [league]}``: Rescue, OnStage, Soccer, whatever order the leagues were
        made in."""
        out: dict[str, list] = {}
        for league in self.tournament.leagues.order_by("order", "abbrev"):
            out.setdefault(league.league_type, []).append(league)
        return {d: out[d] for d in sorted(out, key=Sport.ordered().index)}

    @cached_property
    def leagues(self) -> dict:
        return {lg.pk: lg for leagues in self.by_discipline.values() for lg in leagues}

    @cached_property
    def teams(self) -> dict:
        """``{team id: (league id, name)}``."""
        from core.models import Team

        return {
            pk: (league_id, name)
            for pk, league_id, name in Team.objects.filter(
                league__tournament=self.tournament
            ).values_list("pk", "league_id", "name")
        }

    def discipline_of_league(self, league_id) -> str | None:
        """``None`` for a league the tournament does not have (any more)."""
        league = self.leagues.get(league_id)
        return league.league_type if league else None

    def discipline_of_team(self, team_id) -> str | None:
        return self.discipline_of_league(self.teams[team_id][0]) if team_id in self.teams else None

    @cached_property
    def contact_kinds(self) -> tuple[str, ...]:
        """The keys of the tournament's contact kinds, in order: Member and Mentor
        and any a host added. What a section without an explicit ``contacts`` list tells."""
        from core.teams import contact_kinds

        return contact_kinds.keys_of(self.tournament)

    @cached_property
    def contact_names(self) -> dict[str, str]:
        from core.teams import contact_kinds

        return contact_kinds.name_map(self.tournament)

    @cached_property
    def contacts(self) -> dict:
        """``{team id: [(lower-cased email, kind)]}``."""
        from core.models import TeamContact

        out: dict[int, list] = {}
        for team_id, email, kind in TeamContact.objects.filter(
            team__league__tournament=self.tournament
        ).values_list("team_id", "email", "kind"):
            out.setdefault(team_id, []).append((email.lower(), kind))
        return out

    @cached_property
    def referees(self) -> dict:
        """``{referee id: {name, active, user_id, email}}`` (email: the person's account's, else
        the person's own)."""
        from soccer.models import Referee

        rows = (
            Referee.objects.filter(tournament=self.tournament)
            .order_by("person__last_name", "person__first_name", "pk")
            .values_list(
                "pk",
                "person__first_name",
                "person__last_name",
                "active",
                "person__user_id",
                "person__user__email",
                "person__email",
            )
        )
        return {
            pk: {
                "name": f"{first} {last}".strip(),
                "active": active,
                "user_id": user_id,
                "email": (user_email or email or "").lower(),
            }
            for pk, first, last, active, user_id, user_email, email in rows
        }

    @cached_property
    def referee_leagues(self) -> dict:
        """``{referee id: {league id}}`` of the active referees."""
        from soccer.models import RefereeLeagueEligibility

        out: dict[int, set] = {}
        for referee_id, league_id in RefereeLeagueEligibility.objects.filter(
            referee__tournament=self.tournament,
            referee__active=True,
            league__tournament=self.tournament,
        ).values_list("referee_id", "league_id"):
            out.setdefault(referee_id, set()).add(league_id)
        return out

    @cached_property
    def volunteers(self) -> dict:
        """``{volunteer id: {name, user_id, email}}``."""
        from core.people.models import Person

        return {
            pk: {"name": f"{first} {last}".strip(), "user_id": user_id, "email": email.lower()}
            for pk, first, last, user_id, email in Person.objects.filter(
                tournament=self.tournament, status=Person.Status.APPROVED
            )
            .order_by("last_name", "first_name", "pk")
            .values_list("pk", "first_name", "last_name", "user_id", "email")
        }

    @cached_property
    def volunteer_leagues(self) -> dict:
        """``{volunteer id: {league id or None}}``: the leagues of their roles (None: a role with
        no league). Roles carrying a permission are reached through ``grants`` instead."""
        from core.people.models import Person, RoleAssignment

        out: dict[int, set] = {}
        for volunteer_id, league_id in RoleAssignment.objects.filter(
            role__tournament=self.tournament,
            person__status=Person.Status.APPROVED,
            role__permission="",
        ).values_list("person_id", "role__league_id"):
            out.setdefault(volunteer_id, set()).add(league_id)
        return out

    @cached_property
    def grants(self) -> dict:
        """``{discipline: {user id}}``: holders of a permission of that sport (``soccer.*``)."""
        from core.people.service import held_permissions

        out: dict[str, set] = {}
        for user_id, key in held_permissions(
            person__tournament=self.tournament, person__user__isnull=False
        ).values_list("person__user_id", "role__permission"):
            out.setdefault(key.split(".")[0], set()).add(user_id)
        return out

    @cached_property
    def accounts(self) -> set:
        """The accounts that can be named: hosts, role holders and volunteers with a login."""
        from core.models import TournamentMembership

        ids = set(
            TournamentMembership.objects.filter(tournament=self.tournament).values_list(
                "user_id", flat=True
            )
        )
        ids |= set().union(*self.grants.values()) if self.grants else set()
        ids |= {v["user_id"] for v in self.volunteers.values() if v["user_id"]}
        return ids


# --- The audience of an event ---------------------------------------------------------------


def effective(event) -> Audience:
    """The audience of an event: the stored one, else that of its scope columns (an event
    written outside the services)."""
    if event.audience:
        return Audience.from_json(event.audience)
    return of_columns(event) if event.pk else Audience()


def of_columns(event) -> Audience:
    """The audience of a saved event's scope columns, whatever audience it stores."""
    from django.db.models import prefetch_related_objects

    prefetch_related_objects([event], "teams__league")
    return Audience.of_scope(
        disciplines=event.discipline_list,
        leagues={league.pk: league.league_type for league in event.leagues.all()},
        teams={team.pk: team.league.league_type for team in event.teams.all()},
        referees={referee.pk for referee in event.staff_referees.all()},
        users={user.pk for user in event.staff_users.all()},
    )


def people_reached(event, directory: Directory) -> Recipients:
    """The people an event keeps busy and tells, without its teams. Of an event with scope
    columns only that is whom it names: reading them needs no team or league rows."""
    if event.audience or not event.pk:
        return Audience.from_json(event.audience).people_reached(directory)
    return Audience.of_scope(
        referees={referee.pk for referee in event.staff_referees.all()},
        users={user.pk for user in event.staff_users.all()},
    ).people_reached(directory)


def seen(event, directory: Directory | None) -> Audience:
    """The audience as people saw it at the last Publish: the snapshot's, else that of the
    snapshot's scope and people (only this reads ``directory``: a snapshot from before events had
    an audience), else the event's own (never published). The people seated on it now are always
    in: seats are staff information kept out of the snapshot (``TeamEvent.publish_snapshot``),
    but whoever runs an item is told about it."""
    snap = event.published_snapshot
    if snap is None:
        return effective(event)
    if snap.get("audience"):
        published = Audience.from_json(snap["audience"])
    else:
        scope, people = snap.get("scope") or {}, snap.get("people") or {}
        published = Audience.of_scope(
            disciplines=scope.get("disciplines", ()),
            leagues={i: directory.discipline_of_league(i) for i in scope.get("leagues", ())},
            teams={i: directory.discipline_of_team(i) for i in scope.get("teams", ())},
            referees=people.get("referees", ()),
            users=people.get("users", ()),
        )
    seated = event.seat_keys()
    return published.with_people(seated) if seated else published
