"""The People area: Everyone (every person with their roles, organizers on top), adding and
deleting a person. The CSV import is ``people_import``, the Roles page ``role_setup``.

Organizers (hosts, region admins, site admins) see everyone; a sport's committee
(``volunteers.manage`` there) sees, adds and gives roles to the people of its sport. Editing a
person, deleting, importing and the Roles page are organizers' only: these rows hold personal
data. Roles are given through ``core.people.role_tokens`` (``assign_roles``, gated by
``assignable_roles``); every save that gives roles mails them once (``_notify``).
"""

import logging
from collections import Counter
from functools import cached_property

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Case, IntegerField, Q, Value, When
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.views import View
from django.views.generic import ListView
from django.views.generic.edit import CreateView

from core.forms.volunteer import VolunteerForm
from core.ids import parse_pk
from core.mail.volunteer_texts import address, notify_grant
from core.mixins import CapabilityRequiredMixin, TournamentLockedPostMixin
from core.models import (
    League,
    Person,
    RegionAdmin,
    RoleAssignment,
    TournamentMembership,
)
from core.people.accommodation import astray_pks, astray_warnings
from core.people.applications import wishes_changed
from core.people.appointing import may_appoint
from core.people.approval_models import ApprovalMode
from core.people.approvers import leave_loc
from core.people.models import in_discipline, in_leagues
from core.people.onsite import onsite_delete_refusal
from core.people.referee_loss import (
    referee_delete_loss,
    referee_delete_refusal,
    refuse_referee_loss,
)
from core.people.role_tokens import (
    assign_roles,
    assigned_tokens,
    attach_role_summaries,
    editable_options,
    gained_warnings,
    grid_groups,
    group_options,
    guarded_tokens,
    holding,
    role_options,
    sport_options,
    without_roles,
)
from core.people.service import (
    permission_role,
    refused_message,
)
from core.people.updates import note_unread, referee_updated_ids
from core.people.visa_letters import letter_of
from core.people.visa_models import detach_letter
from core.roles import REVIEWER_ROLES, Cap, Sport
from core.views.auth import _get_or_create_user
from core.views.badges import people_badge_context
from core.views.onsite import PeopleLayoutMixin, onsite_context
from core.web.crud import ConfirmDeleteView, FormPageMixin
from core.web.nav import NextUrlMixin, append_next, safe_next_url
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    leagues_cleaner,
    multi_cleaner,
    resolve_filters,
    sport_key,
)

logger = logging.getLogger(__name__)


class _PeopleManagerMixin(CapabilityRequiredMixin):
    """Organizers only: the pages holding everyone's personal data and the role setup."""

    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE


def _notify(granted) -> None:
    """Mail each ``(person, newly granted permission keys)`` pair once: their account, or their
    e-mail before they have one (``address``)."""
    for volunteer, keys in granted:
        if keys and address(volunteer):
            roles = [permission_role(volunteer.tournament, key) for key in keys]
            notify_grant(volunteer, volunteer.tournament, roles)


class _PersonScopedMixin(_PeopleManagerMixin):
    @cached_property
    def person(self) -> Person:
        # Scoped to the URL tournament so a foreign person pk 404s.
        return get_object_or_404(self.tournament.people, pk=self.kwargs["pk"])

    def get_object(self, queryset=None):
        return self.person


# The sports with a People page of their own among their tools, and its URL name.
SPORT_LIST_URLS = {
    League.Type.RESCUE: "rescue:people",
    League.Type.SOCCER: "soccer:people",
    League.Type.ONSTAGE: "onstage:people",
}


def managed_sports(staff) -> list[str]:
    """The sports whose people the caller of ``staff`` manages (``volunteers.manage`` there)."""
    return [
        value
        for value, _label in League.Type.ordered_choices()
        if Cap.VOLUNTEERS_MANAGE in staff.caps(None, value)
    ]


class _PeopleAccessMixin(CapabilityRequiredMixin):
    """Everyone and what it posts: ``volunteers.manage`` in some sport. An organizer sees the
    whole tournament, or one sport with ``?sport=``; anyone else (a sport's committee) sees the
    people of a sport they manage: the one ``?sport=`` names, else their first. A sport's own
    tool page (``fixed_sport``) needs the capability in that sport."""

    required_caps = Cap.VOLUNTEERS_MANAGE
    fixed_sport = ""

    @cached_property
    def is_host(self) -> bool:
        # Who manages all volunteers: the organizers and the junior execs.
        return Cap.TOURNAMENT_VOLUNTEERS_MANAGE in self.staff.caps()

    @cached_property
    def sport(self) -> str:
        if self.fixed_sport:
            return self.fixed_sport
        asked = self.request.GET.get("sport", "")
        if self.is_host:
            return asked if asked in League.Type.values else ""
        sports = managed_sports(self.staff)
        return asked if asked in sports else (sports[0] if sports else "")

    @cached_property
    def options(self):
        return editable_options(self.tournament, self.sport, organizer=self.staff.everything)

    @cached_property
    def guarded_tokens(self) -> set[str]:
        """The role tokens a save changes only against what the page showed: the permission
        roles and the referee role (:func:`core.people.role_tokens.assign_roles`)."""
        return guarded_tokens(self.options)

    @cached_property
    def list_url(self) -> str:
        """Where this page's people are listed: a sport's tool page for that page, else
        Everyone (with the page's sport)."""
        if self.fixed_sport:
            return self.url(SPORT_LIST_URLS[self.fixed_sport])
        url = self.url("tournament:people")
        return f"{url}?sport={self.sport}" if self.sport else url


def _reviewer_drop_warnings(people, tournament) -> dict[int, dict[str, str]]:
    """``{person pk: {reviewer role key: warning}}``: unticking a reviewer role drops every review
    the person submitted in its sport, so the box says how many first."""
    from documents.coverage import counting_reviews, no_longer_count

    warnings = {}
    for person in people:
        for sport, key in REVIEWER_ROLES.items():
            if key in person.assigned_tokens and person.user_id is not None:
                text = no_longer_count(counting_reviews(person.user, tournament, sport))
                if text:
                    warnings.setdefault(person.pk, {})[key] = text
    return warnings


NOT_SET = "none"

#: People on one page of the table or the grid.
PAGE_SIZE = 50


class PeopleListView(PeopleLayoutMixin, _PeopleAccessMixin, ListView):
    """Everyone: the organizers, then every approved person with their roles (table or grid,
    saved as they are ticked), :data:`PAGE_SIZE` to a page; organizers also get the On site layout,
    check-ins and food vouchers (``core.views.onsite``). Its POST adds and removes organizers
    (``core.people.appointing``) and says what an exec looks after."""

    required_caps = {"GET": Cap.VOLUNTEERS_MANAGE, "POST": Cap.TOURNAMENT_HOSTS_MANAGE}
    template_name = "people/list.html"
    context_object_name = "people"

    @cached_property
    def filter_spec(self) -> FilterSpec:
        sport_leagues = (
            self.tournament.leagues.filter(league_type=self.sport) if self.sport else None
        )
        fields = {
            "q": clean_text,
            "league": leagues_cleaner(
                self.tournament,
                within=None if sport_leagues is None else sport_leagues.values("pk"),
            ),
            "role": multi_cleaner({option.token for option in self.options}),
            "unassigned": lambda raw: raw if raw == "1" else None,
        }
        if not self.sport:
            fields["league_type"] = multi_cleaner({*League.Type.values, NOT_SET})
        return FilterSpec(
            key=sport_key("people", self.sport),
            fields=fields,
            multi=frozenset({"league", "league_type", "role"}),
            carry=("sport",),
        )

    @cached_property
    def filter_state(self):
        return resolve_filters(self.request, self.tournament, self.filter_spec)

    @cached_property
    def filters(self) -> dict:
        values = self.filter_state.values
        types = [self.sport] if self.sport else values.get("league_type", [])
        roles = values.get("role", [])
        return {
            "q": values.get("q", ""),
            "leagues": values.get("league", []),
            # Several may be picked (pick lists); empty means all. The single-value keys are
            # for the grid: set only when exactly one is picked.
            "league_types": types,
            "league_type": types[0] if len(types) == 1 else "",
            "roles": roles,
            "role": roles[0] if len(roles) == 1 else "",
            "unassigned": "unassigned" in values,
        }

    def in_scope(self):
        """The approved people of the page's sport (every one without a sport): the total the
        filters narrow."""
        people = self.tournament.people.filter(status=Person.Status.APPROVED)
        return in_discipline(people, self.sport) if self.sport else people

    def get_queryset(self):
        """Everyone the filters leave, on every page: the badges print them all."""
        if self.layout == "onsite":  # it lists its own rows
            return Person.objects.none()
        filters = self.filters
        qs = self.tournament.people.filter(status=Person.Status.APPROVED)
        if filters["q"]:
            query = filters["q"]
            qs = qs.filter(
                Q(first_name__icontains=query)
                | Q(last_name__icontains=query)
                | Q(email__icontains=query)
                | Q(preferences__icontains=query)
                | Q(external_id__iexact=query)
            )
        if filters["leagues"]:
            qs = in_leagues(qs, filters["leagues"])
        if filters["league_types"]:
            wanted = Q(pk__in=[])
            for kind in filters["league_types"]:
                if kind == NOT_SET:
                    wanted |= Q(league_type="")
                else:
                    wanted |= Q(
                        pk__in=in_discipline(self.tournament.people.all(), kind).values("pk")
                    )
            qs = qs.filter(wanted)
        if filters["roles"]:
            held_pks = set()
            for token in filters["roles"]:
                held_pks |= set(
                    holding(self.tournament.people.all(), token).values_list("pk", flat=True)
                )
            qs = qs.filter(pk__in=held_pks)
        if filters["unassigned"]:
            qs = without_roles(qs)
        # Pre-sorted by league type so a host works through one family at a time; those
        # with none set come last.
        not_set = Case(
            When(league_type="", then=Value(1)), default=Value(0), output_field=IntegerField()
        )
        by_type = Case(
            *(
                When(league_type=key, then=Value(position))
                for position, (key, _label) in enumerate(League.Type.ordered_choices())
            ),
            default=Value(99),
            output_field=IntegerField(),
        )
        return (
            qs.distinct()
            .select_related("group_league")
            .order_by(not_set, by_type, "last_name", "first_name", "id")
        )

    def get(self, request, *args, **kwargs):
        """Next names the person it starts from (``from``): a role saved on the open page can take
        people out of the filter, and the page number alone would then skip as many. The address
        ends up with the number of the page that lists that person, without ``from``."""
        if "from" not in request.GET:
            return super().get(request, *args, **kwargs)
        params = request.GET.copy()
        start = params.pop("from")[-1]
        pks = self.listed_pks(self.get_queryset())
        if start in pks:
            params["page"] = pks.index(start) // PAGE_SIZE + 1
        return redirect(f"{request.path}?{params.urlencode()}#people-list")

    @staticmethod
    def listed_pks(people) -> list[str]:
        return [str(pk) for pk in people.values_list("pk", flat=True)]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        if self.request.GET.get("badges") == "1":
            attach_role_summaries(ctx["people"], self.options)
            self.template_name = "badges/preview.html"
            return {**ctx, **people_badge_context(self, ctx["people"])}
        pks = self.listed_pks(ctx["people"])
        page = Paginator(pks, PAGE_SIZE).get_page(self.request.GET.get("page"))
        end = page.number * PAGE_SIZE
        people = list(ctx["people"][end - PAGE_SIZE : end])
        attach_role_summaries(people, self.options)
        ctx["page"], ctx["people"] = page, people
        ctx["next_from"] = pks[end] if page.has_next() else None
        ctx["is_host"] = self.is_host
        ctx["sets_areas"] = self.staff.everything
        ctx["may_manage_organizers"] = may_appoint(self.request.user, self.tournament)
        ctx["areas"] = [("", "Exec, all areas"), *TournamentMembership.Area.choices]
        ctx["international"] = self.tournament.approval_mode == ApprovalMode.INTERNATIONAL
        if ctx["may_manage_organizers"]:
            ctx["known_accounts"] = known_accounts(self.tournament)
        ctx["sport"] = self.sport
        ctx["sport_label"] = League.Type(self.sport).label if self.sport else ""
        ctx["list_url"] = self.list_url
        ctx["on_tool_page"] = bool(self.fixed_sport)
        # The sport rides along: a member of two sports' committees adds to the one shown; from
        # a sport's tool page, Add person returns to that page.
        ctx["create_url"] = append_next(
            self.url("tournament:person_create") + (f"?sport={self.sport}" if self.sport else ""),
            self.list_url if self.fixed_sport else None,
        )
        ctx["assign_url"] = self.url("tournament:people_inline_assign") + (
            f"?sport={self.sport}" if self.sport else ""
        )
        ctx["memberships"] = (
            TournamentMembership.objects.filter(tournament=self.tournament)
            .select_related("user")
            .order_by("user__email")
        )
        ctx["inherited_admins"] = (
            RegionAdmin.objects.filter(region=self.tournament.region)
            .select_related("user")
            .order_by("user__email")
        )
        ctx["layout"], ctx["layout_queries"] = self.layout, self.layout_queries()
        ctx["onsite_offered"] = self.onsite_offered
        ctx.update(assignment_stats(self.tournament, sport=self.sport))
        if self.layout == "onsite":
            return ctx | onsite_context(self)
        ctx["filters"] = self.filters
        ctx["filter_league_types"] = League.Type.ordered_choices()
        discipline_pick = [*League.Type.ordered_choices(), (NOT_SET, "Not set")]
        role_flat = {o.token: o.label for o in self.options}
        leagues = self.tournament.leagues.order_by("order", "abbrev")
        # Grouped like the grid and the pickers: general roles, each sport's (Referee with
        # Soccer's), then each league's.
        role_pick = [
            (group.label, [(o.token, o.label) for o in group.options])
            for group in group_options(self.options, leagues)
        ]
        ctx["leagues"] = leagues.filter(league_type=self.sport) if self.sport else leagues
        ctx["discipline_pick"] = discipline_pick
        ctx["role_pick"] = role_pick
        ctx.update(
            filter_bar_context(
                self.filter_spec,
                self.filter_state,
                shown=page.paginator.count,
                total=self.in_scope().count(),
                noun="person",
                plural="people",
                q_label="Name or email",
                choices=(
                    ("league_type", "League committee", dict(discipline_pick)),
                    ("role", "Role", role_flat),
                    ("unassigned", "Without roles", {"1": "yes"}),
                ),
            )
        )
        ctx["other_raw"] = {"view": "grid"} if self.layout == "grid" else {}
        # The "Updated" mark: an application changed since the last decision, or (for those who
        # read the referee answers) answers with an open row.
        referee_updated = referee_updated_ids(self.staff, people)
        for person in people:
            person.updated = (
                wishes_changed(person) or note_unread(person) or person.pk in referee_updated
            )
            # The permission roles this row is rendered with: posted back so a save only
            # changes what the page showed (see PeopleInlineAssignView).
            person.shown_staff = sorted(person.assigned_tokens & self.guarded_tokens)
        warnings = _reviewer_drop_warnings(people, self.tournament)
        given_by = _given_by(people)
        for person in people:
            person.given_by = given_by.get(person.pk, {})
        if self.layout == "grid":
            ctx["grid_groups"] = grid_groups(
                self.tournament.leagues.all(),
                self.options,
                league_type=self.filters["league_type"],
                people=people,
            )
            for person in people:
                person.grid_cells = grid_cells(
                    person, ctx["grid_groups"], warnings.get(person.pk, {})
                )
        else:
            ctx["role_options"] = self.options
            for person in people:
                person.role_cells = held_cells(person, self.options, warnings.get(person.pk, {}))
        return ctx

    # -- organizers -------------------------------------------------------------------

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action == "set_area":
            return self._set_area(request)
        if not may_appoint(request.user, self.tournament):
            messages.error(request, "The region admins appoint the organizers.")
            return redirect(self.url("tournament:people"))
        if action == "add_organizer":
            return self._add_organizer(request)
        if action == "remove_organizer":
            return self._remove_organizer(request)
        return HttpResponseBadRequest("Unknown action.")

    def _add_organizer(self, request):
        email = (request.POST.get("email") or "").strip().lower()
        back = redirect(self.url("tournament:people"))
        with transaction.atomic():
            user = _get_or_create_user(email) if email else None
            if user is None:
                messages.error(request, "Enter a valid email address.")
                return back
            # Inactive accounts hold no rights (core.scopes): it would only wake on reactivation.
            if not user.is_active:
                messages.error(request, f"{user.email} is deactivated. Pick an active account.")
                return back
            _, created = TournamentMembership.objects.get_or_create(
                user=user,
                tournament=self.tournament,
                defaults={"role": TournamentMembership.Role.HOST, "area": self._area(request)},
            )
        if created:
            messages.success(request, f"{user.email} is now an organizer.")
            notify_grant(user, self.tournament, [])
        else:
            messages.info(request, f"{user.email} already is an organizer.")
        return back

    def _area(self, request) -> str:
        area = request.POST.get("area", "")
        return area if area in TournamentMembership.Area.values else ""

    def _set_area(self, request):
        """What an exec looks after: any of them may say so."""
        membership = get_object_or_404(
            TournamentMembership,
            pk=parse_pk(request.POST.get("pk")),
            tournament=self.tournament,
        )
        membership.area = self._area(request)
        membership.save(update_fields=["area"])
        name = membership.user.get_full_name() or membership.user.email
        messages.success(request, f"{name}: {membership.get_area_display() or 'all areas'}.")
        return redirect(self.url("tournament:people"))

    def _remove_organizer(self, request):
        pk = parse_pk(request.POST.get("pk"))
        if pk is None:
            raise Http404
        membership = get_object_or_404(TournamentMembership, pk=pk, tournament=self.tournament)
        if membership.user_id == request.user.pk:
            messages.error(request, "You cannot remove your own organizer permissions.")
        else:
            membership.delete()
            messages.success(request, f"{membership.user.email} is no longer an organizer.")
        return redirect(self.url("tournament:people"))


class _SportPeopleListView(PeopleListView):
    """A sport's People tool: ``volunteers.manage`` in that sport, declared on the class so the
    route's gate is visible without a request. Organizers are added on Everyone."""

    required_caps = Cap.VOLUNTEERS_MANAGE
    http_method_names = ["get", "head", "options"]


class RescuePeopleListView(_SportPeopleListView):
    fixed_sport = capability_sport = League.Type.RESCUE


class SoccerPeopleListView(_SportPeopleListView):
    fixed_sport = capability_sport = League.Type.SOCCER


class OnStagePeopleListView(_SportPeopleListView):
    fixed_sport = capability_sport = League.Type.ONSTAGE


def _given_by(people) -> dict[int, dict[str, str]]:
    """``{person pk: {role token: e-mail of who gave it}}``: a ticked box says who gave it."""
    given = {}
    rows = RoleAssignment.objects.filter(person__in=people, granted_by__isnull=False).values_list(
        "person_id", "role_id", "role__permission", "granted_by__email"
    )
    for person_id, role_id, permission, email in rows:
        given.setdefault(person_id, {})[permission or str(role_id)] = email
    return given


def _cell(person, token, warnings) -> dict:
    checked = token in person.assigned_tokens
    given_by = getattr(person, "given_by", {}).get(token, "")
    return {
        "checked": checked,
        "drop_warning": warnings.get(token, ""),
        # The hover text of a ticked box.
        "title": (f"Given by {given_by}" if given_by else "Given by: unknown") if checked else "",
    }


def grid_cells(person, groups, warnings=None) -> list[dict]:
    """One cell per role column, in column order; ``warnings`` (role token: text) is what
    unticking costs (``_reviewer_drop_warnings``)."""
    warnings = warnings or {}
    return [
        {
            "token": role.token,
            "label": role.label,
            "referee": role.referee,
            "group_start": index == 0,
            **_cell(person, role.token, warnings),
        }
        for group in groups
        for index, role in enumerate(group.options)
    ]


def held_cells(person, options, warnings) -> list[dict]:
    """The table layout's role picker for ``person`` as the page sends it: the roles they hold.
    ``people.js`` adds the other ``options`` when the picker opens."""
    return [
        {"option": option, **_cell(person, option.token, warnings)}
        for option in options
        if option.token in person.assigned_tokens
    ]


def assignment_stats(tournament, sport="") -> dict:
    """Staffing counts over the whole tournament (on a sport's page, the whole sport), never
    the filtered page, so a filter cannot hide what is left to do. Built-in roles count too.
    """
    people = tournament.people.filter(status=Person.Status.APPROVED).only(
        "pk", "user_id", "tournament_id"
    )
    leagues = tournament.leagues.all()
    options = sport_options(tournament, sport)
    if sport:
        people = in_discipline(people, sport)
        leagues = leagues.filter(league_type=sport)
    held = assigned_tokens(people)
    per_person = [len(tokens) for tokens in held.values()]
    counts = Counter(token for tokens in held.values() for token in tokens)
    groups = [
        {
            "label": group.label,
            "roles": [
                {"name": option.name, "volunteer_count": counts[option.token]}
                for option in group.options
            ],
        }
        for group in group_options(options, leagues)
    ]
    return {
        "stats_totals": {
            "volunteers": len(per_person),
            "assignments": sum(per_person),
            "without_role": sum(1 for count in per_person if count == 0),
            "several_roles": sum(1 for count in per_person if count >= 2),
        },
        "stats_groups": groups,
    }


class PeopleInlineAssignView(TournamentLockedPostMixin, _PeopleAccessMixin, View):
    """Save the per-row league type and roles from the table or the grid.

    The browser autosaves one row at a time and wants JSON (``X-Requested-With: fetch``);
    a plain form POST redirects back to the list as it was left, with a flash.

    Posted for one sport (``?sport=`` on the action URL; a committee always is), it only
    touches the roles that page shows: the person keeps any other sport's roles. A committee
    only reaches people of its sport, and a role the page does not offer is refused, not
    ignored (a forged POST).
    """

    http_method_names = ["post", "options"]

    @cached_property
    def editable(self) -> set[str]:
        return {option.token for option in self.options}

    def locked_post(self, request, *args, **kwargs):
        row_pks = [pk for pk in request.POST.getlist("row") if pk.isdigit()]
        rows = self.tournament.people.filter(pk__in=row_pks, status=Person.Status.APPROVED)
        if not self.is_host:
            rows = in_discipline(rows, self.sport)
        people = list(rows)
        if not people:
            return self.respond(request, "Nothing to save.", ok=False)

        types = {p.pk: request.POST.get(f"row_type_{p.pk}", "") for p in people}
        valid_types = {"", *League.Type.values}
        for person in people:
            if types[person.pk] not in valid_types:
                return self.respond(
                    request,
                    f"Unknown choice of Soccer, Rescue or OnStage for {person.full_name}.",
                    ok=False,
                )
            if not self.is_host and types[person.pk] != person.league_type:
                # A committee changes roles, preserving even a secondary helper's primary type.
                return self.respond(
                    request,
                    f"Only organizers can move {person.full_name} out of {self.sport}.",
                    ok=False,
                )

        held = assigned_tokens(people)
        if refused := self.refused(people, held):
            return self.respond(request, refused_message(refused), ok=False, status=403)
        astray = astray_pks(self.tournament, people)
        granted = []
        try:
            with transaction.atomic():
                granted = [self.save_row(p, types[p.pk], held[p.pk]) for p in people]
        except ValidationError as exc:
            return self.respond(request, " ".join(exc.messages), ok=False, revert=True)
        except IntegrityError:
            return self.respond(
                request,
                "Could not save: a role or person changed in the meantime. Reload the page.",
                ok=False,
            )
        _notify(granted)
        logger.info(
            "people_inline_assign",
            extra={
                "tournament_id": self.tournament.pk,
                "actor_email": request.user.email,
                "row_count": len(people),
            },
        )
        message = (
            f"Saved {people[0].full_name}." if len(people) == 1 else f"Saved {len(people)} row(s)."
        )
        notes = gained_warnings(self.tournament, people, held)
        notes += astray_warnings(self.tournament, people, astray)
        return self.respond(request, " ".join([message, *notes]), ok=True)

    def refused(self, people, held) -> set[str]:
        """Labels of the roles posted for a row that this page does not offer and the person
        does not hold: a committee role, another sport's role (unknown tokens are ignored)."""
        labels = {option.token: option.label for option in role_options(self.tournament)}
        posted = {
            token
            for person in people
            for token in self.request.POST.getlist(f"row_roles_{person.pk}")
            if token in labels and token not in self.editable and token not in held[person.pk]
        }
        return {labels[token] for token in posted}

    def save_row(self, person, league_type: str, held: set[str]) -> tuple:
        """Write one row's league type and roles; returns ``(person, newly granted keys)``.
        ``held`` is what the person holds now: roles this page doesn't show carry over."""
        posted = self.request.POST
        if person.league_type != league_type:
            person.set_disciplines([league_type])
            person.save(update_fields=["league_type", "disciplines"])
        # Absent means "no roles": clearing the last one must actually clear it.
        wanted = (held - self.editable) | (
            set(posted.getlist(f"row_roles_{person.pk}")) & self.editable
        )
        # The permission roles this row displayed: only a change against those is meant, so a
        # stale page never takes what another tab gave since.
        shown = {t for t in posted.getlist(f"shown_{person.pk}") if t in self.guarded_tokens}
        refuse_referee_loss(person, wanted, shown=shown)  # the person's page asks first
        return person, assign_roles(person, wanted, by=self.request.user, shown=shown)

    def respond(self, request, message: str, *, ok: bool, status=None, revert=False):
        """``revert``: a refusal that saved nothing, so the row goes back as it was saved."""
        if request.headers.get("X-Requested-With") == "fetch":
            # The counts move with every save, so hand back fresh markup for them.
            stats = render_to_string(
                "people/_stats.html",
                assignment_stats(self.tournament, sport=self.sport),
                request=request,
            )
            return JsonResponse(
                {"ok": ok, "message": message, "stats": stats, "revert": revert},
                status=status or (200 if ok else 400),
            )
        if status == 403:
            raise PermissionDenied(message)
        (messages.success if ok else messages.error)(request, message)
        # Back to the page that posted: a sport's tool page, or Everyone with its sport.
        if request.POST.get("page") == "tool" and self.sport in SPORT_LIST_URLS:
            back = self.url(SPORT_LIST_URLS[self.sport])
        else:
            back = self.list_url
        query = request.POST.get("query", "")
        if query:
            back += f"{'&' if '?' in back else '?'}{query}"
        return redirect(back)


class _PersonFormMixin(FormPageMixin, NextUrlMixin):
    form_class = VolunteerForm
    template_name = "people/form.html"
    #: The discipline a committee's new person gets ("" for organizers: they pick it).
    form_sport = ""

    def get_form_kwargs(self):
        return {
            **super().get_form_kwargs(),
            "tournament": self.tournament,
            "actor": self.request.user,
            "sport": self.form_sport,
            "referee_hours": Cap.REFEREES_MANAGE in self.staff.caps(None, Sport.SOCCER),
            "dietary": Cap.TOURNAMENT_VOLUNTEERS_MANAGE in self.staff.caps(),
        }

    def form_valid(self, form):
        try:
            with transaction.atomic():
                self.object = form.save()
                granted = form.sync_related(self.object, granted_by=self.request.user)
        except ValidationError as exc:
            form.add_error("assigned_roles", exc)
            return self.form_invalid(form)
        _notify([(self.object, granted)])
        self.show_warnings(form)
        return redirect(self.get_success_url())

    def show_warnings(self, form) -> None:
        for warning in (form.discipline_warning(), *form.role_notes):
            if warning:
                messages.warning(self.request, warning)

    def back_url(self) -> str:
        return self.url("tournament:people")

    def get_success_url(self):
        # Saving returns to whatever page sent the host here (the filtered list); there is no
        # separate detail page (DET-1): the edit page is the one page of a person.
        return safe_next_url(self.request) or self.back_url()

    def get_cancel_url(self):
        return safe_next_url(self.request) or self.back_url()


class PersonCreateView(_PersonFormMixin, _PeopleAccessMixin, CreateView):
    """Add a person, by e-mail with roles: organizers with any role; a sport's committee adds
    them to its sport with the roles it may give (``core.people.role_tokens.editable_options``)."""

    submit_label = "Add person"

    @property
    def form_sport(self) -> str:
        return "" if self.is_host else self.sport

    def back_url(self) -> str:
        return self.list_url

    def get_form_title(self):
        return "Add person"

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        if self.staff.everything:
            form.fields["email"].widget.attrs["list"] = "known-accounts"
        return form

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["known_accounts"] = known_accounts(self.tournament) if self.staff.everything else []
        return ctx


def known_accounts(tournament) -> list:
    """Accounts that already work in this tournament or another of its region: what the
    organizers' e-mail fields suggest. Not every user on the site, and organizers only, so no
    one gets a directory of everyone's email."""
    from core.people.service import held_permissions
    from documents.models import Reviewer
    from soccer.models import Referee

    in_scope = Q(tournament=tournament)
    person_scope = Q(person__tournament=tournament)
    reviewer_scope = Q(league__tournament=tournament)
    if tournament.region:
        in_scope |= Q(tournament__region=tournament.region)
        person_scope |= Q(person__tournament__region=tournament.region)
        reviewer_scope |= Q(league__tournament__region=tournament.region)
    ids = (
        set(TournamentMembership.objects.filter(in_scope).values_list("user", flat=True))
        | set(
            held_permissions(person_scope, person__user__isnull=False).values_list(
                "person__user", flat=True
            )
        )
        | set(Reviewer.objects.filter(reviewer_scope).values_list("user", flat=True))
        | set(
            Referee.objects.filter(in_scope, person__user__isnull=False).values_list(
                "person__user", flat=True
            )
        )
        | set(RegionAdmin.objects.filter(region=tournament.region).values_list("user", flat=True))
    )
    return list(
        get_user_model()
        .objects.filter(pk__in=ids, is_active=True)
        .order_by("email")
        .only("email", "first_name", "last_name")
    )


class PersonDeleteView(_PersonScopedMixin, ConfirmDeleteView):
    def get_success_url(self):
        return self.url("tournament:people")

    def get_confirm_heading(self):
        return f"Delete {self.object.full_name}?"

    @cached_property
    def _refusal(self) -> str | None:  # once per request: the refusal page asks again
        return referee_delete_refusal(self.object) or onsite_delete_refusal(self.object)

    def check_deletable(self) -> str | None:  # a referee's seat or an on-site record keeps them
        return self._refusal

    def form_valid(self, form):
        # Their referee has no match or calendar-item seat (``check_deletable``): it goes
        # first, as the person may not be deleted while it exists.
        from soccer.models import Referee

        Referee.objects.filter(person=self.object).delete()
        detach_letter(self.object)
        leave_loc(self.object)
        return super().form_valid(form)

    def get_confirm_warning(self):
        warning = (
            "Their roles, preferences and past tournaments go with them, and with their "
            "roles the permissions those roles gave their sign-in account."
        )
        if letter_of(self.object):
            warning += " Their visa letter stays under People, Visa letters."
        loss = None if self._refusal else referee_delete_loss(self.object)
        return f"{warning} {loss}" if loss else warning
