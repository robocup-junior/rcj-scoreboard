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

from django.db.models import Q

from core.models import League, Team, TeamContact, Tournament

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


def _resolve_audience(tournament, audience: dict) -> dict:
    """The audience's people as rows: ``{"teams": {team pk: contact kinds}, "referees": {pk:
    Referee}, "volunteers": {pk: Volunteer}, "users": {pk: User}}``. The reading is
    ``core.audience.resolve``, the one resolver every "who is it for" uses (P-M15b)."""
    from core import audience as aud
    from core.models import User
    from core.models_volunteer import Volunteer
    from soccer.models import Referee

    directory = aud.Directory(tournament)
    found = aud.resolve(tournament, audience or {}, directory)
    referees = (
        {
            r.pk: r
            for r in Referee.objects.filter(
                tournament=tournament, active=True, pk__in=found.referees
            ).select_related("user")
        }
        if found.referees
        else {}
    )
    volunteers = (
        {
            v.pk: v
            for v in Volunteer.objects.filter(
                tournament=tournament, pk__in=found.volunteers
            ).select_related("user")
        }
        if found.volunteers
        else {}
    )
    account_ids = found.users & directory.accounts
    users = {u.pk: u for u in User.objects.filter(pk__in=account_ids)} if account_ids else {}
    return {
        "teams": {pk: set(found.team_kinds.get(pk) or ()) for pk in found.teams},
        "referees": referees,
        "volunteers": volunteers,
        "users": users,
    }


def _person(name, email):
    return {"name": name, "email": (email or "").strip()}


def _rescue_missing_items(tournament, names=None) -> dict[int, list[str]]:
    """Mail state for Rescue's document and the wider items its portal already exposes.
    Keep submission content from before timestamps existed complete too."""
    from rescue.documents import DocumentConfig, TeamDocument

    configs = DocumentConfig.objects.filter(
        Q(league__league_type=League.Type.RESCUE)
        | (
            Q(league__isnull=True, sport__in=["", League.Type.RESCUE])
            & ~Q(kind=DocumentConfig.Kind.DOCUMENT)
        ),
        tournament=tournament,
        enabled=True,
    ).exclude(requirement=DocumentConfig.Requirement.OFF)
    if names:
        configs = configs.filter(name__in=names)
    configs = list(configs)
    if not configs:
        return {}
    submitted = set(
        TeamDocument.objects.filter(config__in=configs)
        .filter(Q(submitted_at__isnull=False) | ~Q(answers={}) | Q(files__isnull=False))
        .values_list("profile__team_id", "config_id")
    )
    return {
        team_id: [
            config.name
            for config in configs
            if config.league_id in (None, league_id) and (team_id, config.pk) not in submitted
        ]
        for team_id, league_id in Team.objects.filter(
            league__tournament=tournament, league__league_type=League.Type.RESCUE
        ).values_list("pk", "league_id")
    }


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

    names = rule.get("items") if handin != HANDIN_ANY else None
    missing = missing_items_by_team(tournament, names)
    missing.update(_rescue_missing_items(tournament, names))
    teams = (
        Team.objects.filter(pk__in=resolved["teams"])
        .select_related("league")
        .prefetch_related("contacts")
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
        _person(
            f"{r.first_name} {r.last_name}", (r.user.email if r.user_id else "") or r.login_email
        )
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
    scope = rule.get("scope")
    if scope is not None:
        allowed = set(scope.get("leagues") or [])
        out.teams = [hit for hit in out.teams if hit.team.league_id in allowed]
        out.skipped_teams = [t for t in out.skipped_teams if t.league_id in allowed]
        if not scope.get("referees"):
            out.referees = []
        if not scope.get("people"):
            out.volunteers, out.users = [], []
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
    return {
        "audience": audience,
        "handin": handin if handin in (HANDIN_ANY, HANDIN_MISSING, HANDIN_COMPLETE) else HANDIN_ANY,
        "items": [i for i in post.getlist("items") if i],
        "excluded": [],
    }


def handin_item_names(tournament) -> list[str]:
    """The mail filter's enabled Soccer/Rescue items, including Rescue league documents."""
    from rescue.documents import DocumentConfig

    names = (
        DocumentConfig.objects.filter(
            Q(league__league_type=League.Type.RESCUE)
            | (
                ~Q(kind=DocumentConfig.Kind.DOCUMENT)
                & (
                    Q(league__league_type=League.Type.SOCCER)
                    | Q(league__isnull=True, sport__in=["", League.Type.SOCCER, League.Type.RESCUE])
                )
            ),
            tournament=tournament,
            enabled=True,
        )
        .exclude(requirement=DocumentConfig.Requirement.OFF)
        .order_by("order", "id")
        .values_list("name", flat=True)
    )
    return list(dict.fromkeys(names))


def describe(rule, tournament) -> str:
    """The rule in words, for Drafts and Outgoing mails: "SE teams still missing the Poster
    (7 now) · Soccer referees · Chris Weber"."""
    rule = rule or {}
    audience = rule.get("audience") or {}
    result = evaluate(rule, tournament=tournament)
    leagues = {lg.pk: lg for lg in League.objects.filter(tournament=tournament)}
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
            other_parts.append(
                f"{label} volunteers"
                if section.get("all") or not named
                else f"{', '.join(named)} volunteers"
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
