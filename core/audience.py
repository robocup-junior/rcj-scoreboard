"""The audience of an item (P-C20, AUD-5 b): who an event or a mail is for, in one JSON shape.

The tree is the pick list in group mode: every heading is a value. The shape
(``TeamEvent.audience``; ``EventCategory.default_who`` is the same without ids)::

    {"everyone": false,
     "disciplines": ["soccer"],                # whole disciplines: all three sections of each
     "sections": [
       {"kind": "teams", "discipline": "soccer", "all": false, "leagues": [1], "teams": [55],
        "contacts": ["member", "mentor"]},
       {"kind": "referees", "discipline": "soccer", "all": false, "leagues": [1, 2]},
       {"kind": "volunteers", "discipline": "soccer", "all": true, "leagues": []},
       {"kind": "volunteers", "discipline": null, "all": true}],      # general volunteers
     "people": [user ids]}                      # "Additionally include these people"

``resolve`` turns it into the people reached (distinct, deduplicated by email), ``describe`` into
the live list's lines, ``tree`` into the options with counts. Nothing here writes.

Optional ``"contacts": {discipline: [kinds]}`` says which team contacts a whole discipline (or
Everyone) tells; the default is both.

Optional ``"teams_only": true`` marks an audience carried over from the old scope fields (core
migration 0055, ``from_scope``, ``from_scope_ids``): there, nothing selected meant every team and
a discipline meant its teams, never its referees and volunteers. Such an audience keeps reaching
exactly that: its Everyone and whole disciplines expand to their teams only, and the tree shows it
as the teams headings, so a save from the tree keeps what it showed.

``TeamEvent.audience`` is the source of who an event is for. The scope columns (disciplines,
leagues, teams, staff referees, staff users) are written from it when the event is saved and stay
as the record of who it named; readers of who is reached use ``resolve``, ``team_ids``,
``referee_ids`` and ``user_ids``. An event without an audience (written outside the services)
reads the audience of its columns (``effective``).

The value encoding every tree uses (``from_values`` / ``to_values``)::

    everyone           d:<discipline>          s:<kind>:<discipline>   (kind: teams, referees, volunteers)
    l:<kind>:<league>  t:<team>   r:<referee>  v:<volunteer>   u:<user>
    c:<discipline>:member|mentor               g:volunteers (general volunteers)
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from functools import cached_property

DEFAULT_CONTACTS = ("member", "mentor")
SECTIONS = ("teams", "referees", "volunteers")
PEOPLE = ("referees", "volunteers")
DISCIPLINES = ("soccer", "rescue", "onstage")
#: How the trees list the disciplines (VA-05).
ORDER = ("rescue", "onstage", "soccer")


def discipline_name(discipline: str) -> str:
    """ "Rescue", "OnStage", "Soccer": the kind of league as people write it."""
    from core.models import League

    return League.Type(discipline).label if discipline in League.Type.values else discipline.title()


def empty() -> dict:
    return {"everyone": False, "disciplines": [], "sections": [], "people": []}


def from_scope(*, disciplines=(), leagues=(), teams=(), referees=(), users=()) -> dict:
    """The audience of today's scope fields: nothing selected is everyone; the picked
    disciplines, leagues (``League`` rows) and teams (``Team`` rows) are team sections; the
    staff referees and accounts are people."""
    disciplines = [d for d in disciplines if d]
    league_rows, team_rows = list(leagues), list(teams)
    audience = empty()
    audience["everyone"] = not (disciplines or league_rows or team_rows)
    audience["disciplines"] = sorted(set(disciplines))
    if audience["everyone"] or audience["disciplines"]:
        audience["teams_only"] = True  # the old fields' Everyone was every team (module docs)
    by_discipline: dict[str, dict] = {}
    for league in league_rows:
        by_discipline.setdefault(league.league_type, {"leagues": set(), "teams": set()})[
            "leagues"
        ].add(league.pk)
    for team in team_rows:
        by_discipline.setdefault(team.league.league_type, {"leagues": set(), "teams": set()})[
            "teams"
        ].add(team.pk)
    for discipline, parts in sorted(by_discipline.items()):
        if discipline in audience["disciplines"]:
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
    referee_ids = sorted(r.pk if hasattr(r, "pk") else r for r in referees)
    if referee_ids:
        audience["sections"].append(
            {
                "kind": "referees",
                "discipline": "soccer",
                "all": False,
                "leagues": [],
                "people": referee_ids,
            }
        )
    audience["people"] = sorted(u.pk if hasattr(u, "pk") else u for u in users)
    return audience


@dataclass
class Recipients:
    """Who an audience reaches, as ids. ``contacts`` is ``{kind: {(team id, email)}}``."""

    teams: set = field(default_factory=set)
    #: ``{team id: {contact kinds told}}``: what the sections that reach a team tell of it.
    team_kinds: dict = field(default_factory=dict)
    contacts: dict = field(
        default_factory=lambda: defaultdict(set, {"member": set(), "mentor": set()})
    )
    referees: set = field(default_factory=set)
    volunteers: set = field(default_factory=set)
    users: set = field(default_factory=set)
    lines: list = field(default_factory=list)
    #: ``{volunteer id: lower-cased email}``, so the counts show distinct people.
    emails: dict = field(default_factory=dict)

    @property
    def counts(self) -> dict:
        emails = {e.lower() for kind in self.contacts.values() for _, e in kind}
        return {
            "teams": len(self.teams),
            "members": len({e for _, e in self.contacts["member"]}),
            "mentors": len({e for _, e in self.contacts["mentor"]}),
            #: every kind of contact reached, by key: ``{key: distinct addresses}``
            "by_kind": {k: len({e for _, e in v}) for k, v in self.contacts.items()},
            "referees": len(self.referees),
            "volunteers": len({self.emails.get(v) or f"#{v}" for v in self.volunteers}),
            "people": len(self.users),
            "addresses": len(emails),
        }


def _disciplines(tournament) -> dict[str, list]:
    out: dict[str, list] = {}
    for league in tournament.leagues.order_by("order", "abbrev"):
        out.setdefault(league.league_type, []).append(league)
    # Rescue, OnStage, Soccer everywhere (VA-05), whatever order the leagues were made in.
    return {d: out[d] for d in ORDER if d in out} | {d: v for d, v in out.items() if d not in ORDER}


class Directory:
    """The people and groups of one tournament, read once and shared by every ``resolve`` call
    of a page or a notification pass: an event list costs the same queries as one event."""

    def __init__(self, tournament):
        self.tournament = tournament

    @cached_property
    def by_discipline(self) -> dict[str, list]:
        return _disciplines(self.tournament)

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

    @cached_property
    def contact_kinds(self) -> tuple[str, ...]:
        """The keys of the tournament's contact kinds, in order (TP-12 b): Member and Mentor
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

    @cached_property
    def user_emails(self) -> dict:
        from core.models import User

        ids = set().union(*self.grants.values()) if self.grants else set()
        return dict(User.objects.filter(pk__in=ids).values_list("pk", "email"))


def resolve(
    tournament,
    audience: dict | None,
    directory: Directory | None = None,
    parts: tuple = SECTIONS,
) -> Recipients:
    """The people the audience reaches. Opt-in rules are the notifier's, not this module's.

    Pass one ``directory`` to resolve many audiences of a tournament without new queries.
    ``parts`` limits the sections read (a busy-time reader needs no team contacts)."""
    d = directory or Directory(tournament)
    a = audience or empty()
    by_discipline = d.by_discipline
    out = Recipients()
    league_ids = d.leagues
    # Expand "everyone" and whole disciplines into sections that cover everything.
    sections = list(a.get("sections", []))
    wanted = set(a.get("disciplines", []))
    teams_only = bool(a.get("teams_only"))  # carried over from the old scope fields
    if a.get("everyone"):
        wanted |= set(by_discipline)
        if not teams_only:
            sections.append({"kind": "volunteers", "discipline": None, "all": True})
    kinds_of = a.get("contacts") or {}
    for discipline in sorted(wanted & set(by_discipline)):
        sections.append(
            {
                "kind": "teams",
                "discipline": discipline,
                "all": True,
                "contacts": list(kinds_of.get(discipline, d.contact_kinds)),
            }
        )
        if not teams_only:
            sections += [
                {"kind": "referees", "discipline": discipline, "all": True},
                {"kind": "volunteers", "discipline": discipline, "all": True},
            ]
    for sec in sections:
        kind, discipline = sec.get("kind"), sec.get("discipline")
        if kind not in parts:
            continue
        leagues_here = [lg.pk for lg in by_discipline.get(discipline, [])]
        picked = (
            set(leagues_here)
            if sec.get("all")
            else {i for i in sec.get("leagues", []) if i in league_ids}
        )
        if kind == "teams":
            teams = {t for t, (lg, _) in d.teams.items() if lg in picked} | {
                t for t in sec.get("teams", []) if t in d.teams
            }
            out.teams |= teams
            kinds = [k for k in sec.get("contacts", d.contact_kinds) if k in d.contact_kinds]
            for team_id in teams:
                out.team_kinds.setdefault(team_id, set()).update(kinds)
                for email, ckind in d.contacts.get(team_id, ()):
                    if ckind in kinds:
                        out.contacts[ckind].add((team_id, email))
        elif kind == "referees":
            ids = {i for i in sec.get("people", []) if i in d.referees}
            ids |= {
                r
                for r, leagues in d.referee_leagues.items()
                if leagues & picked and d.referees[r]["active"]
            }
            out.referees |= ids
        elif kind == "volunteers":
            if discipline is None:  # general volunteers: roles with no league
                vols = (
                    {v for v, leagues in d.volunteer_leagues.items() if None in leagues}
                    if sec.get("all")
                    else set()
                )
            else:
                vols = {v for v, leagues in d.volunteer_leagues.items() if leagues & picked}
                if sec.get("all"):
                    out.users |= d.grants.get(discipline, set())
            vols |= {v for v in sec.get("people", []) if v in d.volunteers}
            out.volunteers |= vols
    out.users |= set(a.get("people", []))
    out.emails = {v: d.volunteers[v]["email"] for v in out.volunteers}
    out.lines = describe(tournament, out, a, lambda: d.contact_names)
    return out


def _contact_counts(names_of, counts: dict) -> str:
    """ "3 members, 2 mentors", then one more part for each other kind that reached someone."""
    members, mentors = counts["members"], counts["mentors"]
    text = f"{members} member{'s' if members != 1 else ''}, {mentors} mentor{'s' if mentors != 1 else ''}"
    for key, number in counts["by_kind"].items():
        if key in ("member", "mentor") or not number:
            continue
        # The names are read only when another kind reached someone: no query otherwise.
        text += f", {number} {names_of().get(key, key).lower()} contact{'s' if number != 1 else ''}"
    return text


def describe(
    tournament, recipients: Recipients, audience: dict | None = None, names_of=None
) -> list[str]:
    """The live list: "This will notify: ..." as one line per kind of recipient."""
    from core.teams import contact_kinds

    names_of = names_of or (lambda: contact_kinds.name_map(tournament))
    c = recipients.counts
    lines = []
    if c["teams"]:
        lines.append(
            f"{c['teams']} team{'s' if c['teams'] != 1 else ''} ({_contact_counts(names_of, c)})"
        )
    if c["referees"]:
        lines.append(f"{c['referees']} referee{'s' if c['referees'] != 1 else ''}")
    if c["volunteers"]:
        lines.append(f"{c['volunteers']} volunteer{'s' if c['volunteers'] != 1 else ''}")
    if c["people"]:
        lines.append(
            f"{c['people']} named {'person' if c['people'] == 1 else 'people'} or role holder{'s' if c['people'] != 1 else ''}"
        )
    return lines


def tree(tournament) -> list[dict]:
    """The options with counts: per discipline its three sections and the leagues under them,
    plus Everyone and General volunteers at the top."""
    from core.models import Team
    from core.people.models import Person, RoleAssignment
    from soccer.models import RefereeLeagueEligibility

    by_discipline = _disciplines(tournament)
    teams = {}
    for league_id in Team.objects.filter(league__tournament=tournament).values_list(
        "league_id", flat=True
    ):
        teams[league_id] = teams.get(league_id, 0) + 1
    refs: dict[int, set] = {}
    for league_id, referee_id in RefereeLeagueEligibility.objects.filter(
        league__tournament=tournament, referee__active=True
    ).values_list("league_id", "referee_id"):
        refs.setdefault(league_id, set()).add(referee_id)
    vols: dict = {}
    for league_id, volunteer_id in RoleAssignment.objects.filter(
        role__tournament=tournament, person__status=Person.Status.APPROVED, role__permission=""
    ).values_list("role__league_id", "person_id"):
        vols.setdefault(league_id, set()).add(volunteer_id)
    out = [{"id": "everyone", "label": "Everyone in the tournament", "children": []}]
    for discipline, leagues in by_discipline.items():
        node = {
            "id": f"discipline:{discipline}",
            "label": discipline_name(discipline),
            "children": [],
        }
        node["children"].append(
            {
                "id": f"teams:{discipline}",
                "label": f"{discipline_name(discipline)} teams",
                "contacts": list(DEFAULT_CONTACTS),
                "children": [
                    {
                        "id": f"league:{lg.pk}",
                        "label": f"{lg.name} ({lg.abbrev})",
                        "count": teams.get(lg.pk, 0),
                    }
                    for lg in leagues
                ],
            }
        )
        if discipline == "soccer":  # referees are a soccer model
            node["children"].append(
                {
                    "id": f"referees:{discipline}",
                    "label": f"{discipline_name(discipline)} referees",
                    "children": [
                        {
                            "id": f"referee-league:{lg.pk}",
                            "label": f"{lg.name} ({lg.abbrev})",
                            "count": len(refs.get(lg.pk, ())),
                        }
                        for lg in leagues
                    ],
                }
            )
        node["children"].append(
            {
                "id": f"volunteers:{discipline}",
                "label": f"{discipline_name(discipline)} volunteers",
                "children": [
                    {
                        "id": f"volunteer-league:{lg.pk}",
                        "label": f"{lg.name} ({lg.abbrev})",
                        "count": len(vols.get(lg.pk, ())),
                    }
                    for lg in leagues
                ],
            }
        )
        out.append(node)
    out.append(
        {
            "id": "volunteers:general",
            "label": "General volunteers (no league)",
            "count": len(vols.get(None, ())),
        }
    )
    return out


# --- The value encoding of the trees --------------------------------------------------------


def to_values(audience: dict | None, disciplines=None) -> list[str]:
    """The tree's ticked values for an audience (see the module docstring). ``disciplines``, the
    tournament's, narrows the teams headings of an old-scope Everyone (``teams_only``)."""
    a = audience or empty()
    out: list[str] = []
    if a.get("teams_only"):
        # Carried over from the old scope fields: their teams headings, not Everyone.
        every = DISCIPLINES if disciplines is None else [d for d in DISCIPLINES if d in disciplines]
        wide = every if a.get("everyone") else a.get("disciplines", [])
        out += [f"s:teams:{d}" for d in wide]
    else:
        if a.get("everyone"):
            out.append("everyone")
        out += [f"d:{d}" for d in a.get("disciplines", [])]
    contacts: dict[str, list] = {d: list(k) for d, k in (a.get("contacts") or {}).items()}
    for sec in a.get("sections", []):
        kind, discipline = sec.get("kind"), sec.get("discipline")
        if kind == "volunteers" and discipline is None:
            if sec.get("all"):
                out.append("g:volunteers")
            out += [f"v:{v}" for v in sec.get("people", [])]
            continue
        if sec.get("all"):
            out.append(f"s:{kind}:{discipline}")
        out += [f"l:{kind}:{lg}" for lg in sec.get("leagues", [])]
        if kind == "teams":
            out += [f"t:{t}" for t in sec.get("teams", [])]
            contacts.setdefault(discipline, list(sec.get("contacts", DEFAULT_CONTACTS)))
        elif kind == "referees":
            out += [f"r:{r}" for r in sec.get("people", [])]
        elif kind == "volunteers":
            out += [f"v:{v}" for v in sec.get("people", [])]
    for discipline, kinds in sorted(contacts.items()):
        out += [f"c:{discipline}:{k}" for k in kinds]
    out += [f"u:{u}" for u in a.get("people", [])]
    return list(dict.fromkeys(out))


def from_values(
    values, tournament=None, directory: Directory | None = None, unknown: list | None = None
) -> dict:
    """The audience of the ticked values. Unknown or malformed values are dropped, and so is a
    league, team, referee or volunteer of another tournament (the directory knows only this
    tournament's)."""
    d = directory or Directory(tournament)
    audience = empty()
    secs: dict[tuple, dict] = {}
    contacts: dict[str, list] = {}
    people: set[int] = set()

    def sec(kind, discipline):
        found = secs.get((kind, discipline))
        if found is None:
            found = {"kind": kind, "discipline": discipline, "all": False, "people": set()}
            if kind == "teams":
                found.update(leagues=set(), teams=set())
            elif discipline is not None:
                found["leagues"] = set()
            secs[(kind, discipline)] = found
        return found

    for value in dict.fromkeys(str(v) for v in values or ()):
        parts = value.split(":")
        try:
            number = int(parts[-1]) if len(parts) > 1 else None
        except ValueError:
            number = None
        kind = parts[1] if len(parts) > 1 else None
        if value == "everyone":
            audience["everyone"] = True
        elif value == "g:volunteers":
            sec("volunteers", None)["all"] = True
        elif parts[0] == "d" and len(parts) == 2 and kind in DISCIPLINES:
            audience["disciplines"].append(kind)
        elif (
            parts[0] == "s" and len(parts) == 3 and kind in SECTIONS and parts[2] in d.by_discipline
        ):
            sec(kind, parts[2])["all"] = True
        elif parts[0] == "l" and len(parts) == 3 and kind in SECTIONS and number in d.leagues:
            sec(kind, d.leagues[number].league_type)["leagues"].add(number)
        elif parts[0] == "t" and len(parts) == 2 and number in d.teams:
            sec("teams", d.leagues[d.teams[number][0]].league_type)["teams"].add(number)
        elif parts[0] == "r" and len(parts) == 2 and number in d.referees:
            sec("referees", "soccer")["people"].add(number)
        elif parts[0] == "v" and len(parts) == 2 and number in d.volunteers:
            sec("volunteers", None)["people"].add(number)
        elif (
            parts[0] == "c"
            and len(parts) == 3
            and parts[2] in d.contact_kinds
            and kind in DISCIPLINES
        ):
            contacts.setdefault(kind, []).append(parts[2])
        elif parts[0] == "u" and len(parts) == 2 and number in d.accounts:
            people.add(number)
        elif unknown is not None:
            unknown.append(value)
    audience["disciplines"] = sorted(set(audience["disciplines"]))
    covered = set(audience["disciplines"]) | (
        set(d.by_discipline) if audience["everyone"] else set()
    )
    for discipline in set(contacts) | {disc for (kind, disc) in secs if kind == "teams"}:
        # Both kinds unless the tree says otherwise ("no c: values at all" is the default).
        kinds = [k for k in d.contact_kinds if k in contacts.get(discipline, d.contact_kinds)]
        if ("teams", discipline) in secs:
            secs[("teams", discipline)]["contacts"] = kinds
        if discipline in covered and kinds != list(d.contact_kinds):
            audience.setdefault("contacts", {})[discipline] = kinds
    out = []
    for key in sorted(secs, key=lambda k: (k[0], k[1] or "")):
        found = secs[key]
        for name in ("leagues", "teams", "people"):
            if name in found:
                found[name] = sorted(found[name])
        if not (found["all"] or found.get("leagues") or found.get("teams") or found["people"]):
            continue
        if found["kind"] == "teams" or (found["discipline"] is None and not found["people"]):
            found.pop("people")
        out.append(found)
    audience["sections"] = out
    audience["people"] = sorted(people)
    return audience


# --- The choices of the trees ---------------------------------------------------------------


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def tree_choices(directory: Directory, *, mode: str = "full") -> list:
    """Choices for a ``PickList(group="value")``: Everyone, then per discipline (heading
    ``d:``) its sections (``s:``), the leagues under them (``l:``) and the rows (``t:``,
    ``r:``, ``v:``). ``mode="where"`` is Everyone, discipline, league, team: no sections, no
    referees or volunteers (reminder levels)."""
    from core.web.widgets import PickGroup

    where = mode == "where"
    teams_of: dict[int, list] = {}
    for team_id, (league_id, name) in directory.teams.items():
        teams_of.setdefault(league_id, []).append((team_id, name))
    refs_of: dict[int, list] = {}
    for referee_id, leagues in directory.referee_leagues.items():
        for league_id in leagues:
            refs_of.setdefault(league_id, []).append(referee_id)
    vols_of: dict[int, list] = {}
    for volunteer_id, leagues in directory.volunteer_leagues.items():
        for league_id in leagues:
            if league_id is not None:
                vols_of.setdefault(league_id, []).append(volunteer_id)
    choices: list = [("everyone", "Everyone in the tournament")]
    for discipline, leagues in directory.by_discipline.items():
        title = discipline_name(discipline)
        sections: list = []
        league_groups = []
        for lg in leagues:
            rows = [
                (f"t:{t}", name) for t, name in sorted(teams_of.get(lg.pk, ()), key=lambda r: r[1])
            ]
            if rows:
                league_groups.append(
                    (
                        PickGroup(
                            f"{lg.name} ({lg.abbrev}) · {_plural(len(rows), 'team')}",
                            f"l:teams:{lg.pk}",
                        ),
                        rows,
                    )
                )
        if where:
            # The league headings stand directly under the discipline.
            if league_groups:
                choices.append((PickGroup(title, f"d:{discipline}"), league_groups))
            continue
        if league_groups:
            sections.append((PickGroup(f"{title} teams", f"s:teams:{discipline}"), league_groups))
        if discipline == "soccer":  # referees are a soccer model
            groups = []
            for lg in leagues:
                ids = refs_of.get(lg.pk, [])
                if ids:
                    groups.append(
                        (
                            PickGroup(
                                f"{lg.name} ({lg.abbrev}) · {len(ids)}", f"l:referees:{lg.pk}"
                            ),
                            [
                                (f"r:{r}", directory.referees[r]["name"])
                                for r in sorted(ids, key=lambda r: directory.referees[r]["name"])
                            ],
                        )
                    )
            if groups:
                sections.append(
                    (PickGroup(f"{title} referees", f"s:referees:{discipline}"), groups)
                )
        groups = []
        for lg in leagues:
            ids = vols_of.get(lg.pk, [])
            if ids:
                groups.append(
                    (
                        PickGroup(f"{lg.name} ({lg.abbrev}) · {len(ids)}", f"l:volunteers:{lg.pk}"),
                        [
                            (f"v:{v}", directory.volunteers[v]["name"])
                            for v in sorted(ids, key=lambda v: directory.volunteers[v]["name"])
                        ],
                    )
                )
        if groups:
            sections.append(
                (PickGroup(f"{title} volunteers", f"s:volunteers:{discipline}"), groups)
            )
        if sections:
            choices.append((PickGroup(title, f"d:{discipline}"), sections))
    if not where:
        general = sum(1 for leagues in directory.volunteer_leagues.values() if None in leagues)
        choices.append(("g:volunteers", f"General volunteers (no league) · {general}"))
    return choices


def people_choices(directory: Directory) -> list:
    """Accounts for "Additionally include these people": hosts, role holders, referees with a
    login and volunteers with a login. Values ``u:<user>`` and ``r:<referee>``."""
    from core.models import TournamentMembership, User
    from core.web.widgets import PickGroup

    def label(user):
        return user.get_full_name().strip() or user.email

    host_ids = list(
        TournamentMembership.objects.filter(tournament=directory.tournament).values_list(
            "user_id", flat=True
        )
    )
    volunteer_users = {
        v["user_id"]: v["name"] for v in directory.volunteers.values() if v["user_id"]
    }
    grant_ids = set().union(*directory.grants.values()) if directory.grants else set()
    users = {
        u.pk: u
        for u in User.objects.filter(pk__in={*host_ids, *grant_ids, *volunteer_users}).order_by(
            "email"
        )
    }
    groups = []
    hosts = [
        (f"u:{i}", label(users[i])) for i in sorted(set(host_ids), key=lambda i: label(users[i]))
    ]
    if hosts:
        groups.append((PickGroup(f"Organizers · {len(hosts)}"), hosts))
    for discipline, ids in sorted(directory.grants.items()):
        rows = [(f"u:{i}", label(users[i])) for i in sorted(ids, key=lambda i: label(users[i]))]
        if rows:
            groups.append(
                (
                    PickGroup(f"{discipline_name(discipline)} committee and roles · {len(rows)}"),
                    rows,
                )
            )
    refs = [
        (f"r:{pk}", row["name"])
        for pk, row in directory.referees.items()
        if row["user_id"] or row["email"]
    ]
    if refs:
        groups.append((PickGroup(f"Referees · {len(refs)}"), refs))
    vols = [
        (f"u:{i}", label(users[i])) for i in sorted(volunteer_users, key=lambda i: label(users[i]))
    ]
    if vols:
        groups.append((PickGroup(f"Volunteers · {len(vols)}"), vols))
    return groups


def preview(tournament, values, directory: Directory | None = None) -> dict:
    """The live list: ``{"lines": [...], "included": [values already reached by a section]}``
    for the ticked values. The named people are listed by name."""
    d = directory or Directory(tournament)
    a = from_values(values, directory=d)
    reached = resolve(tournament, a, d)
    lines = [line for line in reached.lines if "named" not in line]
    # Who the ticked sections reach without the named people, to grey them in the list.
    bare = {**a, "people": [], "sections": [dict(sec) for sec in a["sections"]]}
    for sec in bare["sections"]:
        if sec.get("kind") == "referees":
            sec["people"] = []
    sections_only = resolve(tournament, bare, d)
    already = {f"r:{x}" for x in sections_only.referees}
    already |= {f"u:{x}" for x in sections_only.users}
    already |= {
        f"u:{d.volunteers[v]['user_id']}"
        for v in sections_only.volunteers
        if d.volunteers[v]["user_id"]
    }
    already |= {
        f"u:{d.referees[r]['user_id']}" for r in sections_only.referees if d.referees[r]["user_id"]
    }
    names = []
    users = set(a.get("people", ()))
    if users:
        from core.models import User

        for user in User.objects.filter(pk__in=users).order_by("email"):
            if f"u:{user.pk}" not in already:
                names.append(user.get_full_name().strip() or user.email)
    lines += sorted(names)
    return {"lines": lines, "included": sorted(already)}


# --- Readers over an event's audience -------------------------------------------------------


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
    from core.people.service import with_people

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


# --- The category defaults: the audience without ids -----------------------------------------

#: The ticks of the category page and what each one means: team members, team mentors, the
#: soccer referees (referees are a soccer model) and the volunteers of every discipline.
WHO_TICKS = ("teams", "mentors", "referees", "volunteers")


def from_who(values) -> dict:
    """The audience of the category page's ticks, without ids: every team of every discipline
    for the contacts ticked, all referees, all volunteers (and the general ones)."""
    values = set(values or ())
    a = empty()
    contacts = [k for k, tick in (("member", "teams"), ("mentor", "mentors")) if tick in values]
    if contacts:
        for discipline in DISCIPLINES:
            a["sections"].append(
                {
                    "kind": "teams",
                    "discipline": discipline,
                    "all": True,
                    "leagues": [],
                    "teams": [],
                    "contacts": contacts,
                }
            )
    if "referees" in values:
        a["sections"].append({"kind": "referees", "discipline": "soccer", "all": True})
    if "volunteers" in values:
        for discipline in DISCIPLINES:
            a["sections"].append({"kind": "volunteers", "discipline": discipline, "all": True})
        a["sections"].append({"kind": "volunteers", "discipline": None, "all": True})
    return a


def to_who(audience: dict | None) -> list[str]:
    """The category page's ticks of a default audience (the inverse of ``from_who``)."""
    ticks = []
    contacts = {
        k
        for sec in (audience or {}).get("sections", ())
        if sec.get("kind") == "teams" and sec.get("all")
        for k in sec.get("contacts", DEFAULT_CONTACTS)
    }
    if "member" in contacts:
        ticks.append("teams")
    if "mentor" in contacts:
        ticks.append("mentors")
    kinds = {sec.get("kind") for sec in (audience or {}).get("sections", ()) if sec.get("all")}
    if "referees" in kinds:
        ticks.append("referees")
    if "volunteers" in kinds:
        ticks.append("volunteers")
    return ticks
