"""Calendar seats (#553): who an item needs, who may fill a seat, who is on it.

A *need* is ``{"role", "label", "count"}``. A category stores its items'
needs (``EventCategory.needs``); a match needs the league's referees and a run one judge, which
are built in and not stored. A seat's *role* is a key: ``referee`` (the tournament's active
referees), a ``core.roles.ROLES`` key (approved people holding a role with that permission
set), anything else (the slug of a role without a permission set, held by approved people with
an account), or ``""`` (a person named on an item without a seat, shown as Staff). A
``SeatPerson`` is ``"user:<id>"`` or ``"referee:<id>"`` with a display name. Names are staff
information: callers show them only to people who see the schedule (``Cap.SCHEDULE_VIEW``).
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from django.utils.text import slugify
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, pgettext_lazy

from core.people.models import Person, Role, RoleAssignment
from core.people.names import shown_role_name
from core.people.service import held_permissions
from core.roles import INTERVIEWER_ROLE_KEYS, ROLES

REFEREE = "referee"
JUDGE = "rescue.judge"
INTERVIEWER = "interviewer"
STAFF_LABEL = gettext_lazy("Staff")
#: A run needs one judge (built in, not stored).
RUN_NEEDS = ({"role": JUDGE, "label": pgettext_lazy("role", "Judge"), "count": 1},)
MAX_COUNT = 20


@dataclass(frozen=True)
class SeatPerson:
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
            return str(need["label"])
    if not role:
        return str(STAFF_LABEL)
    if role == REFEREE:
        return shown_role_name("Referee")  # not translated
    if role in ROLES:
        return shown_role_name(ROLES[role].display_label)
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
            raise ValueError(_("Name the role of each person needed."))
        count = count or "1"
        if not count.isdigit() or int(count) > MAX_COUNT:
            raise ValueError(
                _("Give how many %(role)s are needed (0 to %(max)s).")
                % {"role": label, "max": MAX_COUNT}
            )
        if int(count) == 0:
            continue
        role = role_key(label)
        if not role:
            raise ValueError(_("%(role)s is not a role name.") % {"role": label})
        if role in seen:
            raise ValueError(_("%(role)s is listed twice.") % {"role": label})
        seen.add(role)
        out.append({"role": role, "label": label, "count": int(count)})
    return out


def needs_of(category) -> list[dict]:
    """A category's stored needs (none for a missing category)."""
    return list(getattr(category, "needs", None) or [])


def match_needs(count: int) -> list[dict]:
    return [{"role": REFEREE, "label": role_label(REFEREE), "count": count}] if count else []


# --- Who may fill a seat -------------------------------------------------------------------


def user_names(tournament, user_ids) -> dict[int, str]:
    """``{user id: name}``: the person's name here when there is one, else the account's
    name, else its email."""
    from core.models import User

    ids = set(user_ids)
    if not ids:
        return {}
    names = {
        pk: f"{first} {last}".strip() or email
        for pk, first, last, email in User.objects.filter(pk__in=ids).values_list(
            "pk", "first_name", "last_name", "email"
        )
    }
    for pk, first, last in Person.objects.filter(
        tournament=tournament, user_id__in=ids
    ).values_list("user_id", "first_name", "last_name"):
        if f"{first} {last}".strip():
            names[pk] = f"{first} {last}".strip()
    return names


def _referee_name(first: str, last: str) -> str:
    return f"{first} {last}".strip()


def offers(tournament, roles) -> dict[str, list[SeatPerson]]:
    """``{role: [SeatPerson]}``: who may fill a seat of each of ``roles``, by name."""
    from soccer.models import Referee

    out: dict[str, list[SeatPerson]] = {role: [] for role in roles}
    held: dict[int, set[str]] = defaultdict(set)
    if REFEREE in out:
        out[REFEREE] = [
            SeatPerson(f"referee:{pk}", _referee_name(first, last))
            for pk, first, last in Referee.objects.filter(
                tournament=tournament, active=True
            ).values_list("pk", "person__first_name", "person__last_name")
        ]
    staff = [role for role in out if role in ROLES]
    if staff:
        for user_id, role in held_permissions(
            person__tournament=tournament,
            person__user__isnull=False,
            role__permission__in=staff,
        ).values_list("person__user_id", "role__permission"):
            held[user_id].add(role)
    if INTERVIEWER in out:
        # The generic Interviewer seat takes the sport interviewers too: Schedule seats them.
        for user_id in held_permissions(
            person__tournament=tournament,
            person__user__isnull=False,
            role__permission__in=INTERVIEWER_ROLE_KEYS,
        ).values_list("person__user_id", flat=True):
            held[user_id].add(INTERVIEWER)
    custom = {role for role in out if role and role != REFEREE and role not in ROLES}
    if custom:
        for user_id, name in RoleAssignment.objects.filter(
            person__tournament=tournament,
            person__status=Person.Status.APPROVED,
            person__user__isnull=False,
            role__permission="",
            role__is_referee=False,
        ).values_list("person__user_id", "role__name"):
            if role_key(name) in custom:
                held[user_id].add(role_key(name))
    names = user_names(tournament, held)
    for user_id, roles_held in held.items():
        for role in roles_held:
            out[role].append(SeatPerson(f"user:{user_id}", names.get(user_id, "")))
    for people in out.values():
        people.sort(key=lambda p: (p.name.lower(), p.key))
    return out


def candidates(tournament, role: str) -> list[SeatPerson]:
    """Who may fill a seat of ``role`` (see the module docstring)."""
    return offers(tournament, [role])[role]


def any_role(tournament) -> list[tuple[str, str]]:
    """``[(role, label)]`` of every role a person can be added with: referee, the staff roles
    and the tournament's roles without a permission set."""
    out = {key: role_label(key) for key in (REFEREE, *ROLES)}
    for name in (
        Role.objects.filter(tournament=tournament, permission="", is_referee=False)
        .order_by("name")
        .values_list("name", flat=True)
    ):
        out.setdefault(role_key(name), name)
    return list(out.items())


# --- Who is on an item ---------------------------------------------------------------------


def event_people(tournament, event_ids) -> dict[int, list[tuple[str, SeatPerson]]]:
    """``{event id: [(role, SeatPerson)]}`` of calendar items."""
    from core.team_events.models import TeamEventReferee, TeamEventUser

    out: dict[int, list[tuple[str, SeatPerson]]] = defaultdict(list)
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
        out[event_id].append((role, SeatPerson(f"user:{user_id}", names.get(user_id, ""))))
    for event_id, referee_id, role, first, last in (
        TeamEventReferee.objects.filter(teamevent_id__in=ids)
        .order_by("pk")
        .values_list(
            "teamevent_id",
            "referee_id",
            "role",
            "referee__person__first_name",
            "referee__person__last_name",
        )
    ):
        out[event_id].append(
            (role, SeatPerson(f"referee:{referee_id}", _referee_name(first, last)))
        )
    return out


def run_people(tournament, run_ids) -> dict[int, list[tuple[str, SeatPerson]]]:
    """``{run id: [(role, SeatPerson)]}`` of rescue runs."""
    from rescue.models import RunPerson

    out: dict[int, list[tuple[str, SeatPerson]]] = defaultdict(list)
    ids = list(run_ids)
    if not ids:
        return out
    rows = list(RunPerson.objects.filter(run_id__in=ids).values_list("run_id", "user_id", "role"))
    names = user_names(tournament, {user_id for _run, user_id, _role in rows})
    for run_id, user_id, role in rows:
        out[run_id].append((role, SeatPerson(f"user:{user_id}", names.get(user_id, ""))))
    return out


def staffing(item_needs, assigned, marks) -> list[dict]:
    """One row per need (``names`` of who fills it, ``missing`` seats), then one per other
    role someone holds on the item (nothing missing).

    ``marks`` is ``{SeatPerson.key: text}`` of the people whose name gets a "!"
    (``core.people.role_shortfalls``); a row with one of them has ``marks``, ``{index in names:
    text}``."""
    by_role: dict[str, list[str]] = {}
    marked: dict[str, dict[int, str]] = {}
    for role, person in assigned:
        names = by_role.setdefault(role, [])
        if text := marks.get(person.key):
            marked.setdefault(role, {})[len(names)] = text
        names.append(person.name)
    out = []
    for need in item_needs:
        names = by_role.pop(need["role"], [])
        out.append(
            {
                "role": need["role"],
                "label": str(need["label"]),  # RUN_NEEDS holds a lazy one
                "names": names,
                "missing": max(0, need["count"] - len(names)),
            }
        )
    for role, names in by_role.items():
        out.append({"role": role, "label": role_label(role), "names": names, "missing": 0})
    for row in out:
        if row["role"] in marked:
            row["marks"] = marked[row["role"]]
    return out
