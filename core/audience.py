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

Status (step 3): ``TeamEvent.audience`` mirrors the event's scope fields (``from_scope``), which
stay the source of the notifications until the readers are switched to ``resolve``.
"""

from __future__ import annotations

from dataclasses import dataclass, field

DEFAULT_CONTACTS = ("member", "mentor")
SECTIONS = ("teams", "referees", "volunteers")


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
    contacts: dict = field(default_factory=lambda: {"member": set(), "mentor": set()})
    referees: set = field(default_factory=set)
    volunteers: set = field(default_factory=set)
    users: set = field(default_factory=set)
    lines: list = field(default_factory=list)

    @property
    def counts(self) -> dict:
        emails = {e.lower() for kind in self.contacts.values() for _, e in kind}
        return {
            "teams": len(self.teams),
            "members": len({e for _, e in self.contacts["member"]}),
            "mentors": len({e for _, e in self.contacts["mentor"]}),
            "referees": len(self.referees),
            "volunteers": len(self.volunteers),
            "people": len(self.users),
            "addresses": len(emails),
        }


def _disciplines(tournament) -> dict[str, list]:
    out: dict[str, list] = {}
    for league in tournament.leagues.order_by("order", "abbrev"):
        out.setdefault(league.league_type, []).append(league)
    return out


def resolve(tournament, audience: dict | None) -> Recipients:
    """The people the audience reaches. Opt-in rules are the notifier's, not this module's."""
    from core.models import StaffGrant, Team, TeamContact
    from core.models_volunteer import Volunteer, VolunteerAssignment
    from soccer.models import Referee, RefereeLeagueEligibility

    a = audience or empty()
    by_discipline = _disciplines(tournament)
    out = Recipients()
    league_ids = {lg.pk: lg for leagues in by_discipline.values() for lg in leagues}
    # Expand "everyone" and whole disciplines into sections that cover everything.
    sections = list(a.get("sections", []))
    wanted = set(a.get("disciplines", []))
    if a.get("everyone"):
        wanted |= set(by_discipline)
        sections.append({"kind": "volunteers", "discipline": None, "all": True})
    for discipline in sorted(wanted & set(by_discipline)):
        sections += [
            {
                "kind": "teams",
                "discipline": discipline,
                "all": True,
                "contacts": list(DEFAULT_CONTACTS),
            },
            {"kind": "referees", "discipline": discipline, "all": True},
            {"kind": "volunteers", "discipline": discipline, "all": True},
        ]
    for sec in sections:
        kind, discipline = sec.get("kind"), sec.get("discipline")
        leagues_here = [lg.pk for lg in by_discipline.get(discipline, [])]
        picked = (
            leagues_here
            if sec.get("all")
            else [i for i in sec.get("leagues", []) if i in league_ids]
        )
        if kind == "teams":
            teams = set(
                Team.objects.filter(league_id__in=picked).values_list("pk", flat=True)
            ) | set(
                Team.objects.filter(
                    pk__in=sec.get("teams", []), league__tournament=tournament
                ).values_list("pk", flat=True)
            )
            out.teams |= teams
            kinds = [k for k in sec.get("contacts", DEFAULT_CONTACTS) if k in DEFAULT_CONTACTS]
            for team_id, email, ckind in TeamContact.objects.filter(
                team_id__in=teams, kind__in=kinds
            ).values_list("team_id", "email", "kind"):
                out.contacts[ckind].add((team_id, email.lower()))
        elif kind == "referees":
            ids = set(sec.get("people", []))
            if picked:
                ids |= set(
                    RefereeLeagueEligibility.objects.filter(
                        league_id__in=picked, referee__tournament=tournament, referee__active=True
                    ).values_list("referee_id", flat=True)
                )
            out.referees |= set(
                Referee.objects.filter(pk__in=ids, tournament=tournament).values_list(
                    "pk", flat=True
                )
            )
        elif kind == "volunteers":
            roles = VolunteerAssignment.objects.filter(role__tournament=tournament)
            if discipline is None:  # general volunteers: roles with no league
                vols = set(
                    roles.filter(role__league__isnull=True).values_list("volunteer_id", flat=True)
                )
            else:
                vols = set(
                    roles.filter(role__league_id__in=picked).values_list("volunteer_id", flat=True)
                )
                out.users |= (
                    set(
                        StaffGrant.objects.filter(
                            tournament=tournament, role__startswith=f"{discipline}."
                        ).values_list("user_id", flat=True)
                    )
                    if sec.get("all")
                    else set()
                )
            vols |= set(sec.get("people", []))
            out.volunteers |= set(
                Volunteer.objects.filter(pk__in=vols, tournament=tournament).values_list(
                    "pk", flat=True
                )
            )
    out.users |= set(a.get("people", []))
    out.lines = describe(tournament, out, a)
    return out


def describe(tournament, recipients: Recipients, audience: dict | None = None) -> list[str]:
    """The live list: "This will notify: ..." as one line per kind of recipient."""
    c = recipients.counts
    lines = []
    if c["teams"]:
        lines.append(
            f"{c['teams']} team{'s' if c['teams'] != 1 else ''} ({c['members']} members, {c['mentors']} mentors)"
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
    from core.models_volunteer import VolunteerAssignment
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
    for league_id, volunteer_id in VolunteerAssignment.objects.filter(
        role__tournament=tournament
    ).values_list("role__league_id", "volunteer_id"):
        vols.setdefault(league_id, set()).add(volunteer_id)
    out = [{"id": "everyone", "label": "Everyone in the tournament", "children": []}]
    for discipline, leagues in by_discipline.items():
        node = {"id": f"discipline:{discipline}", "label": discipline.title(), "children": []}
        node["children"].append(
            {
                "id": f"teams:{discipline}",
                "label": f"{discipline.title()} teams",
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
                    "label": f"{discipline.title()} referees",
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
                "label": f"{discipline.title()} volunteers",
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
