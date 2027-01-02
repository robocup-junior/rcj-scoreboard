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
the live list's lines, ``tree`` into the options with counts. Nothing here writes. The pick-list
choices and the live preview are in ``core.audience_choices``, the readers over an event's
audience in ``core.audience_readers``.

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
reads the audience of its columns (``effective``). These readers are in
``core.audience_readers``.

The value encoding every tree uses (``from_values`` / ``to_values``)::

    everyone           d:<discipline>          s:<kind>:<discipline>   (kind: teams, referees, volunteers)
    l:<kind>:<league>  t:<team>   r:<referee>  v:<volunteer>   u:<user>
    c:<discipline>:member|mentor               g:volunteers (general volunteers)
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from functools import cached_property

from django.utils.translation import gettext as _
from django.utils.translation import ngettext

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
    parts = [
        ngettext("%(count)s member", "%(count)s members", members) % {"count": members},
        ngettext("%(count)s mentor", "%(count)s mentors", mentors) % {"count": mentors},
    ]
    for key, number in counts["by_kind"].items():
        if key in ("member", "mentor") or not number:
            continue
        # The names are read only when another kind reached someone: no query otherwise.
        kind = names_of().get(key, key).lower()
        parts.append(
            ngettext("%(count)s %(kind)s contact", "%(count)s %(kind)s contacts", number)
            % {"count": number, "kind": kind}
        )
    return ", ".join(parts)


def describe(
    tournament,
    recipients: Recipients,
    audience: dict | None = None,
    names_of=None,
    *,
    named: bool = True,
) -> list[str]:
    """The live list: "This will notify: ..." as one line per kind of recipient. ``named``: the
    line counting the named people too."""
    from core.teams import contact_kinds

    names_of = names_of or (lambda: contact_kinds.name_map(tournament))
    c = recipients.counts
    lines = []
    if c["teams"]:
        lines.append(
            ngettext("%(count)s team (%(contacts)s)", "%(count)s teams (%(contacts)s)", c["teams"])
            % {"count": c["teams"], "contacts": _contact_counts(names_of, c)}
        )
    if c["referees"]:
        lines.append(
            ngettext("%(count)s referee", "%(count)s referees", c["referees"])
            % {"count": c["referees"]}
        )
    if c["volunteers"]:
        lines.append(
            ngettext("%(count)s volunteer", "%(count)s volunteers", c["volunteers"])
            % {"count": c["volunteers"]}
        )
    if c["people"] and named:
        lines.append(
            ngettext(
                "%(count)s named person or role holder",
                "%(count)s named people or role holders",
                c["people"],
            )
            % {"count": c["people"]}
        )
    return lines


def tree(tournament) -> list[dict]:
    """The options with counts: per discipline its three sections and the leagues under them,
    plus Everyone and General Volunteers (the volunteers of no league) at the top."""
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
    out = [{"id": "everyone", "label": _("Everyone in the tournament"), "children": []}]
    for discipline, leagues in by_discipline.items():
        node = {
            "id": f"discipline:{discipline}",
            "label": discipline_name(discipline),
            "children": [],
        }
        node["children"].append(
            {
                "id": f"teams:{discipline}",
                "label": _("%(sport)s teams") % {"sport": discipline_name(discipline)},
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
                    "label": _("%(sport)s referees") % {"sport": discipline_name(discipline)},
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
                "label": _("%(sport)s volunteers") % {"sport": discipline_name(discipline)},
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
            "label": _("General Volunteers"),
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


# --- The category defaults: the audience without ids -----------------------------------------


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
