"""Who a composed mail goes to (P-M15a, F §1): a recipient rule, evaluated now or at send time.

A rule is ``{"audience": <audience JSON>, "handin": "any" | "missing" | "complete",
"items": [item names], "excluded": [team ids]}``. The audience JSON is the shape of
``TeamEvent.audience`` (F §1): ``everyone``, ``disciplines``, ``sections`` of kind ``teams`` /
``referees`` / ``volunteers`` and ``people`` (account ids). The hand-in filter narrows the
**teams only**; referees, volunteers and people pass through unchanged. ``excluded`` team ids
are the ones the host unticked in the recipients table.

``evaluate`` first resolves the audience with the local resolver below. When ``core.audience``
(P-C20) merges, ``_resolve_audience`` is the one function to point at ``core.audience.resolve``.

The result is iterable as ``{"email", "team_id"}`` dicts (what ``Mailing`` expansion wants) and
carries the teams with their missing items in words, the contacts by kind, the other sections
and the counts the live list shows."""

from __future__ import annotations

from dataclasses import dataclass, field

from core.models import League, StaffGrant, Team, TeamContact, Tournament

HANDIN_ANY, HANDIN_MISSING, HANDIN_COMPLETE = "any", "missing", "complete"
CONTACT_KINDS = (TeamContact.Kind.MEMBER.value, TeamContact.Kind.MENTOR.value)


@dataclass
class TeamHit:
    team: Team
    kinds: set[str]
    missing: list[str]
    contacts: list[tuple[str, str]] = field(default_factory=list)  # (kind, email)

    @property
    def missing_text(self) -> str:
        return ", ".join(self.missing) if self.missing else "nothing"


@dataclass
class Recipients:
    teams: list[TeamHit] = field(default_factory=list)
    referees: list[dict] = field(default_factory=list)  # {"name", "email"}
    volunteers: list[dict] = field(default_factory=list)
    users: list[dict] = field(default_factory=list)
    skipped_teams: list[Team] = field(default_factory=list)  # a team with no matching contact

    @property
    def contacts(self) -> dict[str, list[tuple[str, int]]]:
        """``{kind: [(email, team id)]}``."""
        out: dict[str, list[tuple[str, int]]] = {kind: [] for kind in CONTACT_KINDS}
        for hit in self.teams:
            for kind, email in hit.contacts:
                out[kind].append((email, hit.team.pk))
        return out

    def addresses(self) -> list[dict]:
        """``[{"email", "team_id"}]``, one per (team, address) and one per other person, in order."""
        rows, seen = [], set()

        def add(email, team_id):
            email = (email or "").strip()
            key = (team_id, email.lower())
            if email and key not in seen:
                seen.add(key)
                rows.append({"email": email, "team_id": team_id})

        for hit in self.teams:
            for _kind, email in hit.contacts:
                add(email, hit.team.pk)
        for person in [*self.referees, *self.volunteers, *self.users]:
            add(person["email"], None)
        return rows

    def __iter__(self):
        return iter(self.addresses())

    def __len__(self):
        return len(self.addresses())

    @property
    def counts(self) -> dict:
        kinds = self.contacts
        return {
            "teams": len(self.teams),
            "teams_without_contact": len(self.skipped_teams),
            "members": len(kinds["member"]),
            "mentors": len(kinds["mentor"]),
            "referees": len(self.referees),
            "volunteers": len(self.volunteers),
            "users": len(self.users),
            "addresses": len(self.addresses()),
        }


def _contact_kinds(section) -> set[str]:
    wanted = section.get("contacts")
    return {k for k in (wanted if wanted is not None else CONTACT_KINDS) if k in CONTACT_KINDS}


def _resolve_audience(tournament, audience: dict) -> dict:
    """The local resolver: ``{"teams": {team pk: kinds}, "referees": {pk: Referee},
    "volunteers": {pk: Volunteer}, "users": {pk: User}}``. Replaced by ``core.audience.resolve``
    when P-C20 merges."""
    from core.models import User
    from core.models_volunteer import Volunteer
    from soccer.models import Referee

    audience = audience or {}
    leagues = list(League.objects.filter(tournament=tournament))
    by_type: dict[str, list[int]] = {}
    for league in leagues:
        by_type.setdefault(league.league_type, []).append(league.pk)
    league_ids = {lg.pk for lg in leagues}
    disciplines = set(by_type) if audience.get("everyone") else set(audience.get("disciplines") or [])

    teams: dict[int, set[str]] = {}
    referee_pks: set[int] = set()
    referee_leagues: set[int] = set()
    volunteer_pks: set[int] = set()
    role_leagues: set[int] = set()
    grant_sports: set[str] = set()
    general_volunteers = False
    wanted_team_leagues: list[tuple[set[int], set[str]]] = []
    wanted_team_ids: list[tuple[set[int], set[str]]] = []

    for discipline in disciplines:
        wanted_team_leagues.append((set(by_type.get(discipline, [])), set(CONTACT_KINDS)))
        role_leagues |= set(by_type.get(discipline, []))
        grant_sports.add(discipline)
        if discipline == League.Type.SOCCER:
            referee_leagues |= set(by_type.get(discipline, []))
    if audience.get("everyone"):
        general_volunteers = True

    for section in audience.get("sections") or []:
        kind = section.get("kind")
        discipline = section.get("discipline")
        own = set(by_type.get(discipline, [])) if discipline else set()
        chosen = {int(i) for i in section.get("leagues") or []} & league_ids
        if kind == "teams":
            kinds = _contact_kinds(section)
            if section.get("all"):
                chosen |= own
            wanted_team_leagues.append((chosen, kinds))
            wanted_team_ids.append(({int(i) for i in section.get("teams") or []}, kinds))
        elif kind == "referees":
            if section.get("all"):
                chosen |= own
            referee_leagues |= chosen
            referee_pks |= {int(i) for i in section.get("people") or []}
        elif kind == "volunteers":
            if discipline is None:
                general_volunteers = general_volunteers or bool(section.get("all", True))
            else:
                if section.get("all"):
                    chosen |= own
                    grant_sports.add(discipline)
                role_leagues |= chosen
            volunteer_pks |= {int(i) for i in section.get("people") or []}

    for ids, kinds in wanted_team_leagues:
        if ids:
            for pk in Team.objects.filter(league_id__in=ids, league__tournament=tournament).values_list(
                "pk", flat=True
            ):
                teams.setdefault(pk, set()).update(kinds)
    for ids, kinds in wanted_team_ids:
        if ids:
            for pk in Team.objects.filter(pk__in=ids, league__tournament=tournament).values_list(
                "pk", flat=True
            ):
                teams.setdefault(pk, set()).update(kinds)

    referees = {}
    if referee_leagues or referee_pks:
        from django.db.models import Q

        referees = {
            r.pk: r
            for r in Referee.objects.filter(tournament=tournament, active=True)
            .filter(Q(league_eligibilities__league_id__in=referee_leagues) | Q(pk__in=referee_pks))
            .select_related("user")
            .distinct()
        }

    volunteers: dict[int, Volunteer] = {}
    volunteer_qs = Volunteer.objects.filter(tournament=tournament).select_related("user")
    if role_leagues:
        for v in volunteer_qs.filter(assignments__role__league_id__in=role_leagues).distinct():
            volunteers[v.pk] = v
    if general_volunteers:
        league_bound = volunteer_qs.filter(assignments__role__league__isnull=False)
        for v in (
            volunteer_qs.filter(assignments__role__league__isnull=True)
            .exclude(pk__in=league_bound.values("pk"))
            .distinct()
        ):
            volunteers[v.pk] = v
    if volunteer_pks:
        for v in volunteer_qs.filter(pk__in=volunteer_pks):
            volunteers[v.pk] = v

    user_ids = {int(i) for i in audience.get("people") or []}
    if grant_sports:
        for role_user in StaffGrant.objects.filter(tournament=tournament).values_list("user_id", "role"):
            if role_user[1].split(".")[0] in grant_sports:
                user_ids.add(role_user[0])
    users = {u.pk: u for u in User.objects.filter(pk__in=user_ids)}
    return {"teams": teams, "referees": referees, "volunteers": volunteers, "users": users}


def _person(name, email):
    return {"name": name, "email": (email or "").strip()}


def evaluate(rule, tournament=None, now=None) -> Recipients:
    """The people ``rule`` reaches at ``now`` (default: now). Accepts ``evaluate(rule, tournament=…)``
    and ``evaluate(tournament, rule)``. ``now`` only matters to the hand-in state, which is read
    live; it is part of the signature so a scheduled send passes its own time."""
    if isinstance(rule, Tournament):
        rule, tournament = tournament or {}, rule
    rule = rule or {}
    resolved = _resolve_audience(tournament, rule.get("audience") or {})
    handin = rule.get("handin") or HANDIN_ANY
    excluded = {int(i) for i in rule.get("excluded") or []}

    from rescue.materials import missing_items_by_team

    missing = missing_items_by_team(tournament, rule.get("items") if handin != HANDIN_ANY else None)
    teams = Team.objects.filter(pk__in=resolved["teams"]).select_related("league").prefetch_related(
        "contacts"
    )
    out = Recipients()
    for team in sorted(teams, key=lambda t: (t.league.order, t.league.name, t.name)):
        if team.pk in excluded:
            continue
        gaps = missing.get(team.pk, [])
        if handin == HANDIN_MISSING and not gaps:
            continue
        if handin == HANDIN_COMPLETE and gaps:
            continue
        kinds = resolved["teams"][team.pk]
        contacts = [(c.kind, c.email.lower()) for c in team.contacts.all() if c.kind in kinds]
        hit = TeamHit(team=team, kinds=kinds, missing=gaps, contacts=contacts)
        out.teams.append(hit)
        if not contacts:
            out.skipped_teams.append(team)
    out.referees = [
        _person(f"{r.first_name} {r.last_name}", (r.user.email if r.user_id else "") or r.login_email)
        for r in sorted(resolved["referees"].values(), key=lambda r: (r.last_name, r.first_name))
    ]
    out.volunteers = [
        _person(f"{v.first_name} {v.last_name}", v.email or (v.user.email if v.user_id else ""))
        for v in sorted(resolved["volunteers"].values(), key=lambda v: (v.last_name, v.first_name))
    ]
    out.users = [
        _person(u.get_full_name() or u.email, u.email)
        for u in sorted(resolved["users"].values(), key=lambda u: u.email)
    ]
    # One person is one address: a referee who also volunteers is counted once, as a referee.
    seen: set[str] = set()
    for attr in ("referees", "volunteers", "users"):
        kept = []
        for person in getattr(out, attr):
            key = person["email"].lower()
            if key and key not in seen:
                seen.add(key)
                kept.append(person)
        setattr(out, attr, kept)
    return out
