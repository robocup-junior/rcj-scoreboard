"""The people of a calendar item (#553): who it needs, who may fill a seat, who is on it.

A *need* is ``{"role", "label", "count"}``. A category stores its items' needs
(``EventCategory.needs``); a match needs the league's referees and a run one judge, which are
built in and not stored.

A *role* is a key:

- ``referee``: the tournament's active referees (``soccer.Referee``);
- a ``core.roles.ROLES`` key: the accounts holding that staff role here (``StaffGrant``; a
  volunteer holds it through the same grant, ``core.builtin_roles.holding``);
- anything else: a custom volunteer role, the slug of its name (``role_key``), held by
  volunteers with an account who are assigned a role of that name;
- ``""``: a person named on an item without a seat (shown as Staff).

A ``Person`` is ``"user:<id>"`` or ``"referee:<id>"`` with a display name. Names are staff
information: callers show them only to people who see the schedule (``Cap.SCHEDULE_VIEW``).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from django.utils.text import slugify

from core.roles import ROLES

REFEREE = "referee"
JUDGE = "rescue.judge"
INTERVIEWER = "interviewer"
STAFF_LABEL = "Staff"
#: A run needs one judge (built in, not stored).
RUN_NEEDS = ({"role": JUDGE, "label": "Judge", "count": 1},)
MAX_COUNT = 20


@dataclass(frozen=True)
class Person:
    key: str
    name: str


def split_key(key: str) -> tuple[str, int] | None:
    """``("user", 5)`` for ``"user:5"``; ``None`` for anything else."""
    kind, _, pk = (key or "").partition(":")
    if kind in ("user", "referee") and pk.isdigit():
        return kind, int(pk)
    return None


def role_key(label: str) -> str:
    """The role a need labelled ``label`` asks for: a built-in staff role when the label is
    that role's label (with or without its sport), else the slug of the label."""
    text = " ".join((label or "").split())
    lowered = text.lower()
    # The calendar's generic Interviewer seat predates the sport-specific scoring roles.
    if lowered == INTERVIEWER:
        return INTERVIEWER
    for key, role in ROLES.items():
        if lowered in (role.label.lower(), role.display_label.lower()):
            return key
    return slugify(text).replace("-", "_")[:60]


def role_label(role: str, needs=()) -> str:
    for need in needs:
        if need["role"] == role:
            return need["label"]
    if not role:
        return STAFF_LABEL
    if role == REFEREE:
        return "Referee"
    if role in ROLES:
        return ROLES[role].display_label
    return role.replace("_", " ").capitalize()


def clean_needs(rows) -> list[dict]:
    """Needs from ``(label, count)`` rows as typed on the categories page: an empty row or a
    count of 0 is no need, a label without a count needs one. Raises ``ValueError`` with the
    reason."""
    out, seen = [], set()
    for label, count in rows:
        label = " ".join((label or "").split())[:60]
        count = str(count or "").strip()
        if not label and not count:
            continue
        if not label:
            raise ValueError("Name the role of each person needed.")
        count = count or "1"
        if not count.isdigit() or int(count) > MAX_COUNT:
            raise ValueError(f"Give how many {label} are needed (0 to {MAX_COUNT}).")
        if int(count) == 0:
            continue
        role = role_key(label)
        if not role:
            raise ValueError(f"{label} is not a role name.")
        if role in seen:
            raise ValueError(f"{label} is listed twice.")
        seen.add(role)
        out.append({"role": role, "label": label, "count": int(count)})
    return out


def needs_of(category) -> list[dict]:
    """A category's stored needs (none for a missing category)."""
    return list(getattr(category, "needs", None) or [])


def match_needs(count: int) -> list[dict]:
    return [{"role": REFEREE, "label": "Referee", "count": count}] if count else []


# --- Who may fill a seat -------------------------------------------------------------------


def user_names(tournament, user_ids) -> dict[int, str]:
    """``{user id: name}``: the volunteer's name here when there is one, else the account's
    name, else its email."""
    from core.models import User, Volunteer

    ids = set(user_ids)
    if not ids:
        return {}
    names = {
        pk: f"{first} {last}".strip() or email
        for pk, first, last, email in User.objects.filter(pk__in=ids).values_list(
            "pk", "first_name", "last_name", "email"
        )
    }
    for pk, first, last in Volunteer.objects.filter(
        tournament=tournament, user_id__in=ids
    ).values_list("user_id", "first_name", "last_name"):
        if f"{first} {last}".strip():
            names[pk] = f"{first} {last}".strip()
    return names


def _referee_name(first: str, last: str) -> str:
    return f"{first} {last}".strip()


def offers(tournament, roles) -> dict[str, list[Person]]:
    """``{role: [Person]}``: who may fill a seat of each of ``roles``, by name."""
    from core.models import StaffGrant, VolunteerAssignment
    from soccer.models import Referee

    out: dict[str, list[Person]] = {role: [] for role in roles}
    held: dict[int, set[str]] = defaultdict(set)
    if REFEREE in out:
        out[REFEREE] = [
            Person(f"referee:{pk}", _referee_name(first, last))
            for pk, first, last in Referee.objects.filter(
                tournament=tournament, active=True
            ).values_list("pk", "first_name", "last_name")
        ]
    staff = [role for role in out if role in ROLES]
    if staff:
        for user_id, role in StaffGrant.objects.filter(
            tournament=tournament, role__in=staff
        ).values_list("user_id", "role"):
            held[user_id].add(role)
    custom = {role for role in out if role and role != REFEREE and role not in ROLES}
    if custom:
        for user_id, name in VolunteerAssignment.objects.filter(
            volunteer__tournament=tournament, volunteer__user__isnull=False
        ).values_list("volunteer__user_id", "role__name"):
            if role_key(name) in custom:
                held[user_id].add(role_key(name))
    names = user_names(tournament, held)
    for user_id, roles_held in held.items():
        for role in roles_held:
            out[role].append(Person(f"user:{user_id}", names.get(user_id, "")))
    for people in out.values():
        people.sort(key=lambda p: (p.name.lower(), p.key))
    return out


def candidates(tournament, role: str) -> list[Person]:
    """Who may fill a seat of ``role`` (see the module docstring)."""
    return offers(tournament, [role])[role]


def any_role(tournament) -> list[tuple[str, str]]:
    """``[(role, label)]`` of every role a person can be added with: referee, the staff roles
    and the tournament's custom volunteer roles."""
    from core.models import VolunteerRole

    out = {REFEREE: "Referee"}
    out.update({key: role.display_label for key, role in ROLES.items()})
    for name in (
        VolunteerRole.objects.filter(tournament=tournament)
        .order_by("name")
        .values_list("name", flat=True)
    ):
        out.setdefault(role_key(name), name)
    return list(out.items())


# --- Who is on an item ---------------------------------------------------------------------


def event_people(tournament, event_ids) -> dict[int, list[tuple[str, Person]]]:
    """``{event id: [(role, Person)]}`` of calendar items."""
    from core.team_event_models import TeamEventReferee, TeamEventUser

    out: dict[int, list[tuple[str, Person]]] = defaultdict(list)
    ids = list(event_ids)
    if not ids:
        return out
    rows = list(
        TeamEventUser.objects.filter(teamevent_id__in=ids)
        .order_by("pk")
        .values_list("teamevent_id", "user_id", "role")
    )
    names = user_names(tournament, {user_id for _event, user_id, _role in rows})
    for event_id, user_id, role in rows:
        out[event_id].append((role, Person(f"user:{user_id}", names.get(user_id, ""))))
    for event_id, referee_id, role, first, last in (
        TeamEventReferee.objects.filter(teamevent_id__in=ids)
        .order_by("pk")
        .values_list(
            "teamevent_id", "referee_id", "role", "referee__first_name", "referee__last_name"
        )
    ):
        out[event_id].append((role, Person(f"referee:{referee_id}", _referee_name(first, last))))
    return out


def run_people(tournament, run_ids) -> dict[int, list[tuple[str, Person]]]:
    """``{run id: [(role, Person)]}`` of rescue runs."""
    from rescue.models import RunPerson

    out: dict[int, list[tuple[str, Person]]] = defaultdict(list)
    ids = list(run_ids)
    if not ids:
        return out
    rows = list(RunPerson.objects.filter(run_id__in=ids).values_list("run_id", "user_id", "role"))
    names = user_names(tournament, {user_id for _run, user_id, _role in rows})
    for run_id, user_id, role in rows:
        out[run_id].append((role, Person(f"user:{user_id}", names.get(user_id, ""))))
    return out


def staffing(item_needs, assigned) -> list[dict]:
    """One row per need (``names`` of who fills it, ``missing`` seats), then one per other
    role someone holds on the item (nothing missing)."""
    by_role: dict[str, list[str]] = {}
    for role, person in assigned:
        by_role.setdefault(role, []).append(person.name)
    out = []
    for need in item_needs:
        names = by_role.pop(need["role"], [])
        out.append(
            {
                "role": need["role"],
                "label": need["label"],
                "names": names,
                "missing": max(0, need["count"] - len(names)),
            }
        )
    for role, names in by_role.items():
        out.append({"role": role, "label": role_label(role), "names": names, "missing": 0})
    return out


# --- People in an audience -----------------------------------------------------------------


def _referee_sections(audience):
    return [s for s in audience.get("sections", ()) if s.get("kind") == "referees"]


def with_people(audience: dict, people) -> dict:
    """``audience`` naming every one of ``people`` (``Person`` keys or ``Person``s): whoever
    runs an item is told about it and has it on their schedule."""
    from core.audience import empty

    a = {**(audience or empty())}
    a["sections"] = [dict(s) for s in a.get("sections", ())]
    users = set(a.get("people", ()))
    referees = set()
    for person in people:
        found = split_key(getattr(person, "key", person))
        if found is None:
            continue
        (users if found[0] == "user" else referees).add(found[1])
    a["people"] = sorted(users)
    if referees:
        sections = _referee_sections(a)
        if sections:
            section = sections[0]
        else:
            section = {
                "kind": "referees",
                "discipline": "soccer",
                "all": False,
                "leagues": [],
                "people": [],
            }
            a["sections"].append(section)
        section["people"] = sorted(set(section.get("people", ())) | referees)
    return a


def without_people(audience: dict, keys) -> dict:
    """``audience`` without the named ``keys`` (the item's seated people, edited in their own
    rows); a referee section left naming nobody goes."""
    from core.audience import empty

    a = {**(audience or empty())}
    users, referees = set(), set()
    for key in keys:
        found = split_key(key)
        if found is not None:
            (users if found[0] == "user" else referees).add(found[1])
    a["people"] = [u for u in a.get("people", ()) if u not in users]
    sections = []
    for section in a.get("sections", ()):
        section = dict(section)
        if section.get("kind") == "referees" and "people" in section:
            section["people"] = [r for r in section["people"] if r not in referees]
            if not (section.get("all") or section.get("leagues") or section["people"]):
                continue
        sections.append(section)
    a["sections"] = sections
    return a
