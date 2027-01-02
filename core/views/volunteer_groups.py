"""The Groups page (``people/groups/``): the accepted volunteers of one group (a tab per league,
General Volunteers, and for those who place people the ones without a group), where whoever runs
the group gives its roles, with one Save for the page. The rules are in ``core.people.groups``.

It shows names, wishes, days and roles, never contact details: a committee sees General
Volunteers here whose own pages it may not open.
"""

from dataclasses import dataclass
from functools import cached_property, partial

from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Q
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.text import get_text_list
from django.views.generic import TemplateView

from core.concurrency import Stale, posted_token_matches, snapshot_token
from core.ids import parse_pk
from core.mail.volunteer_texts import address, notify_grant
from core.mixins import RoleRequiredMixin, TournamentLockedPostMixin
from core.people.default_roles import is_committee
from core.people.group_sport import join_group_sport, sport_value
from core.people.groups import (
    GENERAL,
    NONE,
    GroupRights,
    group_label,
    group_value,
    in_group,
    set_group,
    suggested_group,
    takes_back_here,
)
from core.people.models import Person, share_leagues
from core.people.role_rules import role_warnings
from core.people.service import give_role, is_competition_role, take_role
from core.views.application_panels import mark_application
from core.web.ui import tab_list


def _held(person) -> list:
    return [assignment.role for assignment in person.assignments.all()]


def choices(roles) -> list[tuple[str, str]]:
    return [(str(role.pk), role.label) for role in roles]


def _token(person) -> str:
    """The group and roles a row showed: a save against others is refused."""
    held = sorted(role.pk for role in _held(person))
    return snapshot_token(person, {"group": group_value(person), "roles": held})


@dataclass(frozen=True)
class Picks:
    """What a row posts: the group and the ids of the ticked roles."""

    group: str
    roles: frozenset


def _shown(group, role_ids) -> str:
    """The picks a row starts with. It only says which rows were touched: the token decides
    whether one is out of date."""
    return f"{group}|{'.'.join(str(pk) for pk in sorted(role_ids))}"


def _saved(people, moved) -> str:
    if not people:
        return "Nothing had changed."
    if len(people) == 1:
        where = f" They are now in {group_label(moved[0])}." if moved else ""
        return f"Saved {people[0].full_name}.{where}"
    names = f"{len(people)} volunteers"
    if len(people) <= 3:
        names = get_text_list([person.full_name for person in people], "and")
    where = f" Moved to another group: {len(moved)}." if moved else ""
    return f"Saved {names}.{where}"


class VolunteerGroupsView(TournamentLockedPostMixin, RoleRequiredMixin, TemplateView):
    """GET one group (``?group=``: a league's id, ``general`` or ``none``); POST the whole page.
    Each row posts ``roles-<id>``, for those who move people ``group-<id>``, and what it showed
    (``token-<id>``, ``shown-<id>``). Only the rows that differ from what they showed are saved,
    and when someone else changed one of those meanwhile, nothing is. ``give_role`` goes to the
    ticked ``volunteers`` on top of their row's own picks. The caller's own row is only shown,
    unless they are an organizer."""

    template_name = "people/groups.html"
    rechecks_rights = True
    rights_read = ("rights", "tabs", "group", "givable", "targets")
    required_role = "the organizers, the volunteer approvers and the league committees"

    @cached_property
    def rights(self) -> GroupRights:
        return GroupRights(self.request.user, self.tournament, self.staff)

    def has_required_role(self, user, tournament) -> bool:
        return self.rights.opens

    @cached_property
    def tabs(self) -> list[tuple[str, str]]:
        return self.rights.tabs()

    @cached_property
    def group(self) -> str:
        asked = self.request.GET.get("group", "")
        values = [value for value, _label in self.tabs]
        return asked if asked in values else values[0]

    @cached_property
    def givable(self) -> list:
        return self.rights.givable(self.group)

    @cached_property
    def targets(self) -> list[tuple[str, str]]:
        """The groups the caller may move the people of this one to."""
        return self.rights.targets(self.group)

    @property
    def page_url(self) -> str:
        url = reverse("tournament:volunteer_groups", kwargs={"slug": self.tournament.slug})
        return f"{url}?group={self.group}"

    def people(self):
        return in_group(
            self.tournament.people.filter(status=Person.Status.APPROVED), self.group
        ).select_related("group_league", "user")

    def counts(self) -> dict[str, int]:
        accepted = self.tournament.people.filter(status=Person.Status.APPROVED)
        by_league = accepted.exclude(group_league=None).values("group_league")
        counts = {
            str(row["group_league"]): row["n"]
            for row in by_league.annotate(n=Count("pk")).order_by()
        }
        rest = accepted.aggregate(
            general=Count("pk", filter=Q(general_volunteer=True)),
            none=Count("pk", filter=Q(group_league=None, group_sport="", general_volunteer=False)),
        )
        by_sport = accepted.exclude(group_sport="").values("group_sport")
        counts |= {
            sport_value(row["group_sport"]): row["n"]
            for row in by_sport.annotate(n=Count("pk")).order_by()
        }
        return {**counts, GENERAL: rest["general"], NONE: rest["none"]}

    def rows(self, kept) -> list[dict]:
        """The rows of the page; ``kept`` holds the picks of a refused save, by person id."""
        people = share_leagues(
            self.people().prefetch_related("assignments__role__league", "availability"),
            self.tournament,
        )
        givable = {role.pk: role for role in self.givable}
        mark_application(people, self.tournament)
        # A league's volunteers need a role of the competition; a job alone lets nobody score.
        needed = is_competition_role if self.rights.sport(self.group) else bool
        targets = dict(self.targets)
        rows = []
        for person in people:
            held = _held(person)
            own = self.rights.own_row(person)
            mine = {} if own else givable
            here = {role.pk for role in held if role.pk in mine and takes_back_here(role)}
            fixed = [role for role in held if role.pk not in here]
            fixed_pks = {role.pk for role in fixed}
            offered = [role for role in mine.values() if role.pk not in fixed_pks]
            row = {
                "person": person,
                "key": str(person.pk),
                "own": own,
                "group_name": group_label(person),
                "fixed": fixed,
                # Three lists, one field: a general role never looks like one that lets them score.
                "seats": choices(role for role in offered if is_committee(role)),
                "roles": choices(
                    role for role in offered if is_competition_role(role) and not is_committee(role)
                ),
                "general": choices(role for role in offered if not is_competition_role(role)),
                "ticked": [str(pk) for pk in here],
                "group": group_value(person)
                or next(
                    filter(
                        targets.__contains__,
                        [suggested_group(person, self.rights.all_leagues)],
                    ),
                    "",
                ),
                "without_role": not any(map(needed, held)),
                "token": _token(person),
                "shown": _shown(group_value(person), here),
            }
            if picked := kept.get(person.pk):
                row["group"], row["ticked"] = picked.group or row["group"], list(picked.roles)
            rows.append(row)
        return sorted(rows, key=lambda row: not row["without_role"])

    def get_context_data(self, *, stale=None, kept=None, **kwargs):
        rows = self.rows(kept or {})
        counts = self.counts()
        base = self.page_url.partition("?")[0]
        return super().get_context_data(
            tabs=tab_list(
                self.group,
                [
                    (value, f"{label} ({counts.get(value, 0)})", f"{base}?group={value}")
                    for value, label in self.tabs
                ],
            ),
            group=self.group,
            group_name=dict(self.tabs)[self.group],
            rows=rows,
            without_role=sum(row["without_role"] for row in rows),
            places=self.rights.places,
            moves=bool(self.targets),
            gives=bool(self.givable),
            # Nobody gets a committee seat along with others.
            role_choices=choices(role for role in self.givable if not is_committee(role)),
            ticked_people=self.request.POST.getlist("volunteers") if kept is not None else [],
            give_role=self.request.POST.get("give_role", "") if kept is not None else "",
            league_tab=bool(self.rights.sport(self.group)),
            group_choices=self.targets,
            stale=stale,
            latest_url=self.page_url,
            **kwargs,
        )

    def refuse(self, kept, status, *, stale=None, error=""):
        """The page again with nothing saved and every pick (``kept``) still there."""
        if error:
            messages.error(self.request, error)
        return self.render_to_response(self.get_context_data(stale=stale, kept=kept), status=status)

    def posted(self) -> tuple[dict, dict]:
        """``(picked, wanted)`` by person id: the rows that differ from what they showed, and
        those with the role given to the ticked volunteers added."""
        data = self.request.POST
        picked = {}
        for name in data:
            prefix, _, key = name.partition("-")
            if prefix != "token" or (pk := parse_pk(key)) is None:
                continue
            row = Picks(data.get(f"group-{pk}", ""), frozenset(data.getlist(f"roles-{pk}")))
            group, _, roles = data.get(f"shown-{pk}", "").partition("|")
            same_roles = row.roles == frozenset(filter(None, roles.split(".")))
            if not same_roles or (row.group and row.group != group):
                picked[pk] = row
        wanted = dict(picked)
        if role := data.get("give_role"):
            for pk in filter(None, map(parse_pk, data.getlist("volunteers"))):
                row = Picks(data.get(f"group-{pk}", ""), frozenset(data.getlist(f"roles-{pk}")))
                wanted[pk] = Picks(row.group, row.roles | {role})
        return picked, wanted

    def locked_post(self, request, *args, **kwargs):
        data = request.POST
        picked, wanted = self.posted()
        if data.get("action") == "give" and not (
            data.get("give_role") and data.getlist("volunteers")
        ):
            return self.refuse(picked, 400, error="Tick the volunteers and pick a role for them.")
        people = list(
            self.tournament.people.select_for_update(no_key=True, of=("self",))
            .filter(pk__in=wanted, status=Person.Status.APPROVED)
            .order_by("pk")
            .prefetch_related("assignments__role__league")
        )
        if len(people) < len(wanted):
            gone = "Someone you changed is no longer an accepted volunteer here. Nothing was saved."
            return self.refuse(picked, 409, error=gone)
        if any(map(self.rights.own_row, people)):
            error = "You cannot change your own group or roles. Nothing was saved."
            return self.refuse(picked, 403, error=error)
        here = set(self.people().filter(pk__in=wanted).values_list("pk", flat=True))
        changed = [
            person
            for person in people
            if person.pk not in here
            or not posted_token_matches(_token(person), data, f"token-{person.pk}")
        ]
        if changed:
            return self.refuse(picked, 409, stale=Stale(*changed))

        givable = {str(role.pk): role for role in self.givable}
        if not all(picks.roles <= set(givable) for picks in wanted.values()):
            error = "You cannot give one of those roles here. Nothing was saved."
            return self.refuse(picked, 400, error=error)
        groups = {"", self.group, *dict(self.targets)}
        if self.targets and any(picks.group not in groups for picks in wanted.values()):
            error = "Pick one of the groups in the list. Nothing was saved."
            return self.refuse(picked, 400, error=error)

        moved = [person for person in people if self.save(person, wanted[person.pk], givable)]
        messages.success(request, _saved(people, moved))
        return redirect(self.page_url)

    def save(self, person, picks, givable) -> bool:
        """Save one row, already checked; whether ``person`` changed group. One message tells
        them their new roles once everything is saved."""
        group = picks.group if self.targets else ""
        moved = bool(group) and group != group_value(person)
        if moved:
            set_group(person, group, self.rights.all_leagues)
            join_group_sport(person)

        held = {str(role.pk): role for role in _held(person)}
        given = []
        for pk, role in givable.items():
            if pk not in picks.roles or pk in held:
                continue
            if give_role(person, role, by=self.request.user)[1]:
                given.append(role)
        for pk, role in held.items():
            if pk in givable and pk not in picks.roles and takes_back_here(role):
                take_role(person, role)
        if given and address(person):
            transaction.on_commit(partial(notify_grant, person, self.tournament, given))
        for text in role_warnings(person, given):
            messages.warning(self.request, f"{person.full_name}: {text}")
        return moved
