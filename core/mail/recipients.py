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

from core.ids import parse_pk
from core.models import League, Team, TeamContact, Tournament

HANDIN_ANY, HANDIN_MISSING, HANDIN_COMPLETE = "any", "missing", "complete"
CONTACT_KINDS = (TeamContact.Kind.MEMBER.value, TeamContact.Kind.MENTOR.value)


@dataclass
class TeamHit:
    team: Team
    kinds: set[str]
    missing: list[str]
    contacts: list[tuple[str, str]] = field(default_factory=list)  # (kind, email)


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


class People:
    """What ``evaluate`` reads of one tournament. A page that evaluates many rules passes the
    same one to each, so what one rule loaded is not read again for the next."""

    def __init__(self, tournament):
        from core import audience as aud

        self.tournament = tournament
        self.directory = aud.Directory(tournament)
        self._rows: dict[type, dict] = {}
        self._missing: dict[tuple, dict] = {}

    def load(self, queryset, pks) -> dict:
        """``{pk: row}`` of the ``pks`` that ``queryset`` has (always the same one per model)."""
        known = self._rows.setdefault(queryset.model, {})
        if new := set(pks) - known.keys():
            known |= dict.fromkeys(new) | {row.pk: row for row in queryset.filter(pk__in=new)}
        return {pk: known[pk] for pk in pks if known[pk] is not None}

    def missing_documents(self, names) -> dict[int, list[str]]:
        from documents.submissions import missing_documents

        key = tuple(names or ())
        if key not in self._missing:
            self._missing[key] = missing_documents(self.tournament, names)
        return self._missing[key]


def _resolve_audience(people: People, audience: dict) -> dict:
    """The audience's people as rows: ``{"teams": {team pk: contact kinds}, "referees": {pk:
    Referee}, "volunteers": {pk: Person}, "users": {pk: User}}``. The reading is
    ``core.audience.resolve``, the one resolver every "who is it for" uses (P-M15b)."""
    from core import audience as aud
    from core.models import User
    from core.people.models import Person
    from soccer.models import Referee

    tournament, directory = people.tournament, people.directory
    found = aud.resolve(tournament, audience or {}, directory)
    return {
        "teams": {pk: set(found.team_kinds.get(pk) or ()) for pk in found.teams},
        "referees": people.load(
            Referee.objects.filter(tournament=tournament, active=True).select_related(
                "person__user"
            ),
            found.referees,
        ),
        "volunteers": people.load(
            Person.objects.filter(tournament=tournament).select_related("user"), found.volunteers
        ),
        # Without a named account the tournament's accounts are not read.
        "users": people.load(User.objects.all(), found.users & directory.accounts)
        if found.users
        else {},
    }


def _person(name, email):
    return {"name": name, "email": (email or "").strip()}


def evaluate(rule, tournament=None, now=None, people: People | None = None) -> Recipients:
    """The people ``rule`` reaches at ``now`` (default: now). Accepts ``evaluate(rule, tournament=…)``
    and ``evaluate(tournament, rule)``. ``now`` only matters to the hand-in state, which is read
    live; it is part of the signature so a scheduled send passes its own time. ``people``: the
    lookup a page shares between several rules of the tournament."""
    if isinstance(rule, Tournament):
        rule, tournament = tournament or {}, rule
    rule = rule or {}
    people = people or People(tournament)
    resolved = _resolve_audience(people, rule.get("audience") or {})
    handin = rule.get("handin") or HANDIN_ANY
    excluded = {int(i) for i in rule.get("excluded") or []}

    names = rule.get("items") if handin != HANDIN_ANY else None
    missing = people.missing_documents(names)
    teams = people.load(
        Team.objects.select_related("league").prefetch_related("contacts"), resolved["teams"]
    )
    out = Recipients()
    for team in sorted(teams.values(), key=lambda t: (t.league.order, t.league.name, t.name)):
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
        _person(
            r.person.full_name,
            (r.person.user.email if r.person.user_id else "") or r.person.email,
        )
        for r in sorted(
            resolved["referees"].values(),
            key=lambda r: (r.person.last_name, r.person.first_name),
        )
    ]
    out.volunteers = [
        _person(f"{v.first_name} {v.last_name}", v.email or (v.user.email if v.user_id else ""))
        for v in sorted(resolved["volunteers"].values(), key=lambda v: (v.last_name, v.first_name))
    ]
    out.users = [
        _person(u.get_full_name() or u.email, u.email)
        for u in sorted(resolved["users"].values(), key=lambda u: u.email)
    ]
    scope = rule.get("scope")
    if scope is not None:
        allowed = set(scope.get("leagues") or [])
        out.teams = [hit for hit in out.teams if hit.team.league_id in allowed]
        out.skipped_teams = [t for t in out.skipped_teams if t.league_id in allowed]
        if not scope.get("referees"):
            out.referees = []
        if not scope.get("people"):
            out.users = []
        # A rule saved before the "volunteers" key existed allowed volunteers with "people".
        if not scope.get("volunteers", scope.get("people")):
            out.volunteers = []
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


# --- The compose screen's helpers -----------------------------------------------------------------


def rule_from_post(post, tournament=None) -> dict:
    """The recipient rule a posted compose form describes: the audience tree's ticked values
    (``audience`` and ``audience__contacts``, the encoding of ``core.audience``), the hand-in
    filter and the item names, and no exclusions (the caller adds those). The rule keeps the
    audience dict of ``core.audience`` (F section 1), so a draft saved before the shared tree
    still opens. A single JSON object in ``audience`` is read as that dict."""
    import json

    from core import audience as aud

    values = [*post.getlist("audience"), *post.getlist("audience__contacts")]
    audience = None
    if len(values) == 1 and values[0].lstrip().startswith("{"):
        try:
            audience = json.loads(values[0])
        except ValueError:
            audience = None
        if not isinstance(audience, dict):
            audience = None
    if audience is None:
        audience = aud.from_values(values, tournament) if values and tournament else aud.empty()
    handin = post.get("handin")
    rule = {
        "audience": audience,
        "handin": handin if handin in (HANDIN_ANY, HANDIN_MISSING, HANDIN_COMPLETE) else HANDIN_ANY,
        "items": [i for i in post.getlist("items") if i],
        "excluded": [],
    }
    leagues = [pk for v in post.getlist("review_league") if (pk := parse_pk(v)) is not None]
    item = post.get("review_item") or ""
    if leagues or item:
        # "Remind reviewers": the reviews the message's ``${open_reviews}`` names.
        rule["reviews"] = {"leagues": leagues, "item": item}
    return rule


def open_reviews(rule, tournament) -> dict[str, str]:
    """``{reviewer email (lower case): their unfinished reviews as text}`` for a rule that
    carries a review scope (``rule["reviews"]``), else ``{}``."""
    reviews = (rule or {}).get("reviews")
    if not reviews:
        return {}
    from documents.submissions import open_review_texts

    # The leagues were narrowed to the sender's own (compose_views._limit_reviews): an empty list
    # names no review, never every league of the tournament.
    leagues = League.objects.filter(tournament=tournament, pk__in=reviews.get("leagues") or [])
    return open_review_texts(tournament, list(leagues), reviews.get("item") or None)


def describe(rule, tournament, people: People | None = None) -> str:
    """The rule in words, for Drafts and Outgoing mails: "SE teams still missing the Poster
    (7 now) · Soccer referees · Chris Weber". ``people`` as for :func:`evaluate`."""
    rule = rule or {}
    audience = rule.get("audience") or {}
    people = people or People(tournament)
    result = evaluate(rule, tournament=tournament, people=people)
    leagues = people.directory.leagues
    team_parts, other_parts = [], []
    if audience.get("everyone"):
        team_parts.append("Everyone")
    for discipline in audience.get("disciplines") or []:
        team_parts.append(f"All {League.Type(discipline).label} teams")
    for section in audience.get("sections") or []:
        kind, discipline = section.get("kind"), section.get("discipline")
        label = League.Type(discipline).label if discipline else "General"
        named = [leagues[i].abbrev for i in section.get("leagues") or [] if i in leagues]
        if kind == "teams":
            if section.get("all"):
                team_parts.append(f"{label} teams")
            team_parts += [f"{abbrev} teams" for abbrev in named]
            if section.get("teams"):
                team_parts.append(f"{len(section['teams'])} team(s)")
        elif kind == "referees":
            other_parts.append(
                f"{label} referees"
                if section.get("all") or not named
                else f"{', '.join(named)} referees"
            )
        elif kind == "volunteers":
            # The volunteers of no league are the "General Volunteers".
            whole = f"{label} volunteers" if discipline else "General Volunteers"
            other_parts.append(
                whole if section.get("all") or not named else f"{', '.join(named)} volunteers"
            )
    text = ", ".join(dict.fromkeys(team_parts))
    if text and rule.get("handin") == HANDIN_MISSING:
        items = rule.get("items") or []
        text += (
            " still missing the " + " or the ".join(items) if items else " still missing something"
        )
    elif text and rule.get("handin") == HANDIN_COMPLETE:
        text += " that handed in everything"
    if text:
        text += f" ({len(result.teams)} now)"
    parts = [text] if text else []
    parts += list(dict.fromkeys(other_parts))
    names = [u["name"] for u in result.users if u["name"]]
    if audience.get("people"):
        shown = names[:3]
        parts.append(", ".join(shown) + (f" and {len(names) - 3} more" if len(names) > 3 else ""))
    return " · ".join(p for p in parts if p) or "nobody"
