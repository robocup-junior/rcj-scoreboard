"""The People area: Everyone (every person with their roles, organizers on top), adding and
editing a person, the volunteer CSV import and the Roles page.

Organizers (hosts, region admins, site admins) see everyone; a sport's committee
(``volunteers.manage`` there) sees, adds and gives roles to the people of its sport. Editing a
person, deleting, importing and the Roles page are organizers' only: these rows hold personal
data. Roles are given through ``core.people.service`` (``assign_roles``, gated by
``assignable_roles``); every save that gives roles mails them once (``_notify``).
"""

import logging
import secrets
import uuid
from collections import Counter
from functools import cached_property

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, IntegerField, Q, Value, When
from django.http import Http404, HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils.http import content_disposition_header
from django.views import View
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, FormView, UpdateView

from core.activity.audit import import_context
from core.archive import lock_tournament
from core.archive_views import TournamentLockedPostMixin
from core.forms.team import CsvUploadForm
from core.forms.volunteer import VolunteerEventForm, VolunteerForm, VolunteerRoleCreateForm
from core.ids import parse_pk
from core.mail.volunteer_texts import notify_grant
from core.mixins import CapabilityRequiredMixin
from core.models import (
    League,
    Person,
    RegionAdmin,
    Role,
    RoleAssignment,
    TournamentMembership,
    VolunteerEvent,
)
from core.people.accommodation import astray_pks, astray_warnings
from core.people.applications import rename_role_wishes, wishes_changed
from core.people.assign_warnings import gained_warnings
from core.people.csv_import import (
    CSV_TEMPLATE_HEADER,
    csv_template,
    needs_staff_confirmation,
    new_role_specs,
    parse_volunteers_csv,
    spec_key,
)
from core.people.default_roles import default_keys_given_by, may_move_account
from core.people.grid import attach_role_summaries, grid_groups
from core.people.models import in_discipline, in_leagues
from core.people.onsite import onsite_delete_refusal
from core.people.referee_loss import (
    referee_delete_loss,
    referee_delete_refusal,
    refuse_referee_loss,
)
from core.people.role_rules import requirements_prefetch
from core.people.service import (
    REFEREE_ROLE,
    REFEREE_SUMMARY,
    assign_roles,
    assigned_tokens,
    builtin_role_names,
    editable_options,
    grant_staff_defaults,
    grantable_keys,
    group_options,
    guarded_tokens,
    holding,
    merge_into_builtin,
    permission_role,
    refused_message,
    role_names,
    role_options,
    sport_options,
    without_roles,
)
from core.people.updates import note_unread, referee_updated_ids
from core.roles import CAP_LABELS, REVIEWER_ROLES, ROLES, SPORTS_ORDERED, Cap, Sport
from core.teams.csv_import import MAX_ROWS
from core.views.auth import _get_or_create_user
from core.views.badges import people_badge_context
from core.views.onsite import onsite_context
from core.views.role_gates import RoleEditGate, RoleRulesGate, RolesPageGate
from core.views.role_requirements import RoleRequirementsMixin
from core.views.team_import import failure_reason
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

DUPLICATE_REASON = "a duplicate email or another constraint collision"


class _PeopleManagerMixin(CapabilityRequiredMixin):
    """Organizers only: the pages holding everyone's personal data and the role setup."""

    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE


def _session_key_for(tournament) -> str:
    return f"volunteer_import:{tournament.pk}"


def _notify(granted) -> None:
    """Mail each ``(person, newly granted permission keys)`` pair once: their account, or their
    e-mail before they have one."""
    for volunteer, keys in granted:
        recipient = volunteer.user if volunteer.user_id is not None else volunteer
        if keys and recipient.email:
            roles = [permission_role(volunteer.tournament, key) for key in keys]
            notify_grant(recipient, volunteer.tournament, roles)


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
        # Only organizers hold the tournament-wide capabilities.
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
        return editable_options(self.tournament, self.sport, organizer=self.is_host)

    @cached_property
    def guarded_tokens(self) -> set[str]:
        """The role tokens a save changes only against what the page showed: the permission
        roles and the referee role (:func:`core.people.service.assign_roles`)."""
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


class PeopleListView(_PeopleAccessMixin, ListView):
    """Everyone: the organizers, then every approved person with their roles (table or grid,
    saved as they are ticked); organizers also get the On site layout, check-ins and food
    vouchers (``core.views.onsite``). Its POST adds and removes organizers (organizers only)."""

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
        if self.layout == "onsite":  # it lists its own rows
            return Person.objects.none()
        filters = self.filters
        qs = self.tournament.people.filter(status=Person.Status.APPROVED).annotate(
            experience_count=Count("experience", distinct=True)
        )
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
        return qs.distinct().order_by(not_set, by_type, "last_name", "first_name", "id")

    @cached_property
    def layout(self) -> str:
        view = self.request.GET.get("view")
        onsite = view == "onsite" and self.is_host and not self.sport  # core.views.onsite
        return "onsite" if onsite else "grid" if view == "grid" else "table"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        people = ctx["people"]
        attach_role_summaries(people, self.options)
        if self.request.GET.get("badges") == "1":
            self.template_name = "badges/preview.html"
            return {**ctx, **people_badge_context(self, people)}
        ctx["is_host"] = self.is_host
        ctx["may_manage_organizers"] = Cap.TOURNAMENT_HOSTS_MANAGE in self.staff.caps()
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
        ctx["onsite_offered"] = self.is_host and not self.sport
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
                shown=len(people),
                total=self.in_scope().count(),
                noun="person",
                plural="people",
                q_label="Name or e-mail",
                choices=(
                    ("league_type", "Sport", dict(discipline_pick)),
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
            person.role_cells = role_cells(person, self.options, warnings.get(person.pk, {}))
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
        return ctx

    def layout_queries(self) -> dict[str, str]:
        """The current query under each layout, so switching keeps what was filtered."""
        queries = {}
        for layout in ("table", "grid", "onsite"):
            params = self.request.GET.copy()
            params.pop("view", None)
            if layout != "table":
                params["view"] = layout
            queries[layout] = params.urlencode()
        return queries

    # -- organizers -------------------------------------------------------------------

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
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
            _, created = TournamentMembership.objects.update_or_create(
                user=user,
                tournament=self.tournament,
                defaults={"role": TournamentMembership.Role.HOST},
            )
        if created:
            messages.success(request, f"{user.email} is now an organizer.")
            notify_grant(user, self.tournament, [])
        else:
            messages.info(request, f"{user.email} already is an organizer.")
        return back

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


def role_cells(person, options, warnings) -> list[dict]:
    """The table layout's role picker for ``person``: every role the page offers."""
    return [{"option": option, **_cell(person, option.token, warnings)} for option in options]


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
        for warning in (form.discipline_warning(), *form.bed_warnings):
            if warning:
                messages.warning(self.request, warning)
        return redirect(self.get_success_url())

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
    them to its sport with the roles it may give (``core.people.service.editable_options``)."""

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
        if self.is_host:
            form.fields["email"].widget.attrs["list"] = "known-accounts"
        return form

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["known_accounts"] = known_accounts(self.tournament) if self.is_host else []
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
        return super().form_valid(form)

    def get_confirm_warning(self):
        warning = (
            "Their roles, preferences and ticked experience go with them, and with their "
            "roles the permissions those roles gave their sign-in account."
        )
        loss = None if self._refusal else referee_delete_loss(self.object)
        return f"{warning} {loss}" if loss else warning


class PeopleImportTemplateView(_PeopleManagerMixin, View):
    """The exact file the upload page expects, with one filled-in example row."""

    http_method_names = ["get", "head", "options"]

    def get(self, request, *args, **kwargs):
        response = HttpResponse(csv_template(self.tournament), content_type="text/csv")
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename="volunteers-template.csv"
        )
        return response


class PeopleImportUploadView(FormPageMixin, _PeopleManagerMixin, FormView):
    """Whole-file errors re-render the upload form; otherwise show the preview.

    Only a preview without row errors is stashed in the session for confirm.
    """

    form_class = CsvUploadForm
    template_name = "people/import_upload.html"
    submit_label = "Upload and preview"

    def get_form_title(self):
        return "Import people"

    def get_cancel_url(self):
        return self.url("tournament:people")

    def get_context_data(self, **kwargs):
        return {
            **super().get_context_data(**kwargs),
            "csv_header": CSV_TEMPLATE_HEADER,
            "max_rows": MAX_ROWS,
        }

    def form_valid(self, form):
        # A stash from an earlier upload must never outlive a newer, failing one: the old
        # Confirm button would import the old file.
        self.request.session.pop(_session_key_for(self.tournament), None)
        default_keys = default_keys_given_by(self.tournament, self.request.user)
        parsed = parse_volunteers_csv(
            form.cleaned_data["csv_file"],
            self.tournament,
            grantable=grantable_keys(self.request.user, self.tournament),
            default_keys=default_keys,
        )
        if parsed.file_errors:
            return self.render_to_response(
                self.get_context_data(form=form, file_errors=parsed.file_errors)
            )

        has_errors = any(row.action == "error" for row in parsed.rows)
        preview_id = None
        people = [] if has_errors else self.people_who_get_roles(parsed.rows, default_keys)
        if not has_errors:
            # Bound to this preview: a confirm from an older tab carries another id.
            preview_id = uuid.uuid4().hex
            self.request.session[_session_key_for(self.tournament)] = {
                "preview_id": preview_id,
                "tournament_pk": self.tournament.pk,
                "rows": [
                    {
                        "row_number": row.row_number,
                        "action": row.action,
                        "data": row.data,
                        "existing_pk": row.existing_pk,
                    }
                    for row in parsed.rows
                ],
                "summary": parsed.summary,
            }
        return render(
            self.request,
            "people/import_preview.html",
            _preview_context(
                self,
                parsed.rows,
                parsed.summary,
                has_errors=has_errors,
                preview_id=preview_id,
                default_roles=[
                    {"key": key, "label": role_names(self.tournament)[key]} for key in default_keys
                ],
                people=people,
            ),
        )

    def people_who_get_roles(self, rows, default_keys) -> list[dict]:
        """New volunteers with an email who get a login account and a roles email on Confirm.

        That is every new volunteer with an email when the tournament has default roles, and
        otherwise the ones whose row names a staff role. Updated volunteers get neither.
        """
        wanted = [
            row
            for row in rows
            if row.action == "create"
            and row.data["email"]
            and (default_keys or any(spec["builtin"] for spec in row.data["assigned_role_specs"]))
        ]
        known = {
            email.lower()
            for email in get_user_model()
            .objects.filter(email__in={row.data["email"] for row in wanted})
            .values_list("email", flat=True)
        }
        return [
            {
                "name": f"{row.data['first_name']} {row.data['last_name']}".strip(),
                "email": row.data["email"],
                "has_account": row.data["email"].lower() in known,
            }
            for row in wanted
        ]


_VOLUNTEER_DIFF = (
    ("external_id", "ID"),
    ("first_name", "first name"),
    ("last_name", "last name"),
    ("email", "email"),
    ("gender", "gender"),
    ("age", "age"),
    ("country", "country"),
    ("english_proficiency", "English"),
    ("notes", "notes"),
    ("preferences", "preferences"),
)


def _row_attr(row, name):
    return row[name] if isinstance(row, dict) else getattr(row, name)


def volunteer_replace_text(rows, tournament) -> dict:
    """What Confirm overwrites on existing volunteers, with the values that replace them.

    A blank cell leaves a field alone, and assigned roles of existing volunteers are never
    touched, so only filled, different cells are listed. Rows may be parsed rows or the
    stashed dicts.
    """
    updates = [r for r in rows if _row_attr(r, "action") == "update"]
    pks = [_row_attr(r, "existing_pk") for r in updates]
    existing = Person.objects.in_bulk(pks)
    notes = []
    for row in updates:
        volunteer = existing.get(_row_attr(row, "existing_pk"))
        if volunteer is None:
            continue
        data = _row_attr(row, "data")
        changes = []
        for field_name, label in _VOLUNTEER_DIFF:
            new = data.get(field_name)
            if new in (None, ""):
                continue
            old = getattr(volunteer, field_name)
            if str(old) != str(new):
                changes.append(f"{label} {str(old) or 'empty'} to {new}")
        if data.get("experience_pks"):
            changes.append(
                f"past tournaments replaced by the {len(data['experience_pks'])} in the file"
            )
        if changes:
            notes.append(f"{volunteer.full_name} ({'; '.join(changes)})")
        else:
            notes.append(f"{volunteer.full_name} (no change)")
    created = sum(1 for r in rows if _row_attr(r, "action") == "create")
    if notes:
        shown = ", ".join(notes[:8])
        more = len(notes) - 8
        replaces = f"{len(notes)} existing volunteer{'s' if len(notes) != 1 else ''}: {shown}" + (
            f", and {more} more" if more > 0 else ""
        )
    else:
        replaces = "nothing: every row is a new volunteer"
    by = "the values from your file; blank cells and assigned roles are left as they are"
    if created:
        by += f"; {created} new volunteer{'s' if created != 1 else ''} added"
    return {"replaces": replaces, "by": by}


def _preview_context(view, rows, summary, *, has_errors=False, **extra) -> dict:
    return {
        "replace_confirm": volunteer_replace_text(rows, view.tournament)
        if not has_errors
        else None,
        **view.scope_context(),
        "rows": rows,
        "summary": summary,
        "has_errors": has_errors,
        "needs_staff_confirmation": needs_staff_confirmation(summary),
        **extra,
    }


class _Unconfirmed(Exception):
    """Rolls back an unticked confirm that grants staff roles the preview did not count.

    That happens when a grant is revoked or an account removed after the preview, or for
    a stash saved before the preview counted them. ``effects`` are the real counts.
    """

    def __init__(self, effects):
        super().__init__()
        self.effects = effects


def _where(row) -> str:
    if row is None:
        return ""
    name = f"{row['data'].get('first_name', '')} {row['data'].get('last_name', '')}".strip()
    return f" at row {row['row_number']} ({name!r})"


class PeopleImportConfirmView(_PeopleManagerMixin, View):
    """Apply the stashed creates + sparse updates atomically; any failure rolls back."""

    http_method_names = ["post", "options"]

    # Blank cells leave the stored value alone; lists are replaced only when non-empty.
    SCALAR_FIELDS = (
        "external_id",
        "first_name",
        "last_name",
        "email",
        "gender",
        "age",
        "country",
        "english_proficiency",
        "notes",
        "preferences",
    )

    def post(self, request, *args, **kwargs):
        key = _session_key_for(self.tournament)
        stash = request.session.get(key)
        ticked = request.POST.get("confirm_staff") == "on"
        if stash and not secrets.compare_digest(
            str(request.POST.get("preview_id", "")), str(stash.get("preview_id", ""))
        ):
            # Another tab uploaded a newer file: show that preview, keep its stash, and
            # import nothing from this older page.
            return self.ask_to_confirm(
                stash,
                stash["summary"],
                confirm_error="This preview is out of date because a newer file was "
                "uploaded. Check the latest preview below and confirm that one.",
            )
        # Keep the role selection separate from the staff-confirmation checkbox.
        self.default_keys = default_keys_given_by(self.tournament, request.user)
        if request.POST.get("default_roles_shown"):
            selected = set(request.POST.getlist("default_roles"))
            self.default_keys = [key for key in self.default_keys if key in selected]
        if stash and not ticked and needs_staff_confirmation(stash["summary"]):
            return self.ask_to_confirm(stash, stash["summary"], default_keys=self.default_keys)
        # Popped up front: every other outcome (success or failure) consumes the stash.
        request.session.pop(key, None)
        if not stash:
            return self.fail("Import session expired; please re-upload your CSV.")

        row = None
        self.created_roles = 0
        self.granted = []
        users = get_user_model().objects
        try:
            with import_context("volunteer_csv"), transaction.atomic():
                # The archive is re-checked on the locked tournament row (#213), before
                # anything else is read or written.
                lock_tournament(self.tournament.pk)
                accounts_before = users.count()
                self.role_pks = self.ensure_roles(stash["rows"])
                for row in stash["rows"]:
                    self.apply_row(row)
                # Staff grants need the tick; a referee role (a label, not a key) does not.
                grants = sum(len([k for k in keys if k in ROLES]) for _, keys in self.granted)
                if grants and not ticked:
                    new_accounts = users.count() - accounts_before
                    raise _Unconfirmed(
                        {"staff_grants": grants, "new_accounts": new_accounts, "emails": grants}
                    )
        except _Unconfirmed as unconfirmed:
            request.session[key] = stash
            return self.ask_to_confirm(
                stash,
                {**stash["summary"], **unconfirmed.effects},
                default_keys=self.default_keys,
            )
        except Person.DoesNotExist:
            return self.fail(f"Import failed{_where(row)}: volunteer was deleted after preview.")
        except (IntegrityError, ValidationError) as exc:
            return self.fail(
                f"Import failed{_where(row)}: {failure_reason(exc, DUPLICATE_REASON)}. "
                "No rows were committed. Please re-upload your CSV."
            )

        _notify(self.granted)
        summary = stash["summary"]
        logger.info(
            "volunteer_import_confirm_success",
            extra={
                "tournament_id": self.tournament.pk,
                "actor_email": request.user.email,
                "create_count": summary["create"],
                "update_count": summary["update"],
                "new_role_count": self.created_roles,
            },
        )
        # Counted here, not from the preview: a role the file invents may have been added
        # by hand between preview and confirm.
        role_note = f", {self.created_roles} new role(s) created" if self.created_roles else ""
        messages.success(
            request,
            f"Import complete: {summary['create']} created, "
            f"{summary['update']} updated{role_note}.",
        )
        return redirect(self.url("tournament:people"))

    def ask_to_confirm(self, stash, summary, confirm_error=None, *, default_keys=None):
        """The preview again, with the staff box; the stash stays so a ticked retry works."""
        return render(
            self.request,
            "people/import_preview.html",
            _preview_context(
                self,
                stash["rows"],
                summary,
                preview_id=stash.get("preview_id"),
                default_roles_shown=default_keys is not None,
                selected_default_roles=default_keys or [],
                confirm_error=confirm_error
                or "Tick the box to confirm the staff roles, accounts and emails before importing.",
            ),
            status=400,
        )

    def apply_row(self, row):
        data = row["data"]
        creating = row["action"] == "create"
        if creating:
            volunteer = Person(tournament=self.tournament)
        else:
            volunteer = Person.objects.select_for_update().get(
                pk=row["existing_pk"], tournament=self.tournament
            )
        if not creating:
            self.check_email_move(volunteer, data["email"])
        for field_name in self.SCALAR_FIELDS:
            value = data[field_name]
            if creating or value not in (None, ""):  # sparse update: blank cell = leave alone
                setattr(volunteer, field_name, value)
        volunteer.full_clean()
        volunteer.save()

        if data["experience_pks"]:
            volunteer.experience.set(data["experience_pks"])
        # Who actually works where is decided in the scoreboard, so a re-import of the
        # registration export never touches assignments a host already made.
        if creating and data["assigned_role_specs"]:
            keys = assign_roles(
                volunteer,
                {self.role_token(spec) for spec in data["assigned_role_specs"]},
                by=self.request.user,
            )
            self.granted.append((volunteer, keys))
        # New people get the tournament's default roles too (#413), on top of the file's.
        # Best effort: no email, or an account that cannot hold roles, just gets none.
        if creating and volunteer.email:
            keys = grant_staff_defaults(
                volunteer,
                self.default_keys,
                by=self.request.user,
            )
            if keys:
                previous = next((g for g in self.granted if g[0] is volunteer), None)
                if previous is not None:
                    previous[1].extend(keys)
                else:
                    self.granted.append((volunteer, keys))

    def check_email_move(self, person, email) -> None:
        """A new e-mail moves the person's sign-in to another account: only for whoever could
        give every role they hold (``core.people.default_roles.may_move_account``, Ruling AA)."""
        if (
            email
            and email.lower() != (person.email or "").lower()
            and not may_move_account(self.request.user, person)
        ):
            raise ValidationError(
                f"{person.full_name} holds roles you cannot give, so only an organizer can "
                "change their email"
            )

    def ensure_roles(self, rows) -> dict[tuple, int]:
        """Custom roles named in the file but missing here are created, not rejected.

        ``get_or_create`` because two previews can race on the same new role name; never a
        role carrying a permission set, nor a role named like a built-in one, in a league or not
        (the parser resolves or refuses those names; a built-in renamed since the preview is
        refused here).
        """
        pks = {}
        sports = dict(self.tournament.leagues.values_list("pk", "league_type"))
        builtin_names = builtin_role_names(self.tournament)
        for spec in new_role_specs(row["data"] for row in rows):
            if spec["name"].strip().lower() in builtin_names:
                raise ValidationError(
                    f"{spec['name']!r} is a built-in role here now: upload the file again"
                )
            role, created = Role.objects.get_or_create(
                tournament=self.tournament,
                league_id=spec["league_pk"],
                name=spec["name"],
                permission="",
                defaults={"sport": sports.get(spec["league_pk"], "")},
            )
            self.created_roles += created
            pks[spec_key(spec)] = role.pk
        return pks

    def role_token(self, spec) -> str:
        """A built-in role's key, or the custom role's pk as a string."""
        return spec["builtin"] or str(spec["pk"] or self.role_pks[spec_key(spec)])

    def fail(self, message):
        logger.warning(
            "volunteer_import_confirm_failed",
            extra={"tournament_id": self.tournament.pk, "actor_email": self.request.user.email},
        )
        messages.error(self.request, message)
        return redirect(self.url("tournament:people_import"))


class RolesView(RolesPageGate, TemplateView):
    """The Roles page: the roles every form, import and the Everyone page resolve against,
    and what each permission set may do. Past tournaments are on Volunteer applications,
    Settings."""

    template_name = "people/setup.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        # Leagues come from the tournament itself; this page only owns roles.
        ctx["leagues"] = self.tournament.leagues.all()
        # Each built-in role with the tournament's row carrying it, which organizers may rename;
        # the referee role last: a built-in role that carries no permission set.
        roles = self.tournament.roles.select_related("league").prefetch_related(
            requirements_prefetch()
        )
        stored = {role.permission: role for role in roles.filter(permission__in=list(ROLES))}
        referee = roles.filter(is_referee=True, league=None).first()
        ctx["builtin_roles"] = [
            {
                "name": stored[key].name if key in stored else preset.display_label,
                "sport": preset.sport.label,
                "summary": preset.summary,
                "role": stored.get(key),
            }
            for key, preset in ROLES.items()
        ] + [
            {
                "name": referee.name if referee else REFEREE_ROLE,
                "sport": Sport.SOCCER.label,
                "summary": REFEREE_SUMMARY,
                "role": referee,
            }
        ]
        # Roles carrying a permission, and the referee role, are the built-in roles above.
        ctx["volunteer_roles"] = roles.filter(permission="", is_referee=False)
        ctx["qualifications"] = self.tournament.qualifications.all()
        names = role_names(self.tournament)
        role_groups = [
            {
                "sport": sport.label,
                # By the name each has here (organizers may rename them above).
                "roles": [
                    {"name": names[r.key], "summary": r.summary, "caps": r.caps}
                    for r in ROLES.values()
                    if r.sport == sport
                ],
            }
            for sport in SPORTS_ORDERED
        ]
        ctx["role_groups"] = role_groups
        ctx["capability_rows"] = [
            {
                "label": CAP_LABELS[cap],
                "cells": [cap in role["caps"] for group in role_groups for role in group["roles"]],
            }
            for cap in Cap
        ]
        return ctx


class _SetupObjectMixin(_PeopleManagerMixin):
    """Roles and past events: tournament-scoped rows that all return to the setup page."""

    model = None
    noun = ""
    #: Extra filters on the row (roles: only custom ones, never those carrying a permission).
    lookup: dict = {}

    def get_object(self, queryset=None):
        return get_object_or_404(
            self.model, pk=self.kwargs["pk"], tournament=self.tournament, **self.lookup
        )

    def get_success_url(self):
        return self.url("tournament:roles")


class _SetupFormMixin(FormPageMixin, _SetupObjectMixin):
    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tournament": self.tournament}

    def get_form_title(self):
        return f"Edit {self.noun}: {self.object}" if self.object else f"New {self.noun}"


class _SetupDeleteMixin(_SetupObjectMixin):
    def get_confirm_heading(self):
        return f"Delete {self.noun} {self.object}?"


class RoleCreateView(RoleEditGate, RoleRequirementsMixin, _SetupFormMixin, FormView):
    """A custom role: one name ticked across several leagues becomes one role per league."""

    form_class = VolunteerRoleCreateForm
    submit_label = "Create"

    def get_form_title(self):
        return "New volunteer role"

    def form_valid(self, form):
        with transaction.atomic():
            roles = form.save()
            self.save_requirements(roles)
        messages.success(self.request, f"Created {', '.join(role.label for role in roles)}.")
        return redirect(self.get_success_url())


class RoleUpdateView(RoleRulesGate, RoleRequirementsMixin, _SetupFormMixin, UpdateView):
    """Any role of the tournament. Organizers may change all of it; the committee of its sport
    only its description and requirements (``RoleRulesGate``). A built-in role (with a
    permission, or the referee role) keeps what it carries: a replace ignores the requirements."""

    model = Role
    noun = "role"

    def form_valid(self, form):
        key = form.cleaned_data.get("merge_into")
        if not key:
            # The stored name and league: the form has already put the new ones on the instance.
            old_name, old_league = Role.objects.values_list("name", "league__name").get(
                pk=self.object.pk
            )
            with transaction.atomic():
                response = super().form_valid(form)
                rename_role_wishes(self.object, old_name, old_league)
                self.save_requirements([self.object])
            return response
        if self.request.POST.get("confirm_replace") != "1":
            return self.render_to_response(
                self.get_context_data(form=form, replace_confirm=self.merge_confirm(key))
            )
        # The stored role, not the form's edited copy: nothing else is saved on a replace.
        role = Role.objects.select_related("league").get(pk=self.object.pk)
        label = role.label
        try:
            with transaction.atomic():
                league = role.league.name if role.league_id else None
                builtin = permission_role(self.tournament, key)
                rename_role_wishes(role, role.name, league, to=builtin)
                granted = merge_into_builtin(role, key, by=self.request.user)
        except ValidationError as exc:
            form.add_error("merge_into", exc)
            return self.form_invalid(form)
        _notify(granted)
        messages.success(
            self.request,
            f"{label} replaced by {role_names(self.tournament)[key]}; "
            f"{len(granted)} volunteer(s) holding it now hold the built-in role.",
        )
        return redirect(self.get_success_url())

    def merge_confirm(self, key) -> dict:
        """What replacing this custom role by the built-in role ``key`` takes and gives."""
        role = Role.objects.select_related("league").get(pk=self.object.pk)
        holders = list(
            Person.objects.filter(assignments__role=role).distinct().order_by("last_name")
        )
        names = ", ".join(v.full_name for v in holders[:8])
        if len(holders) > 8:
            names += f" and {len(holders) - 8} more"
        if holders:
            who = f"held by {len(holders)} volunteer{'s' if len(holders) != 1 else ''} ({names})"
        else:
            who = "held by nobody"
        built_in = role_names(self.tournament)[key]
        return {
            "replaces": f"the custom role {role.label}, {who}. The role is deleted with its assignments.",
            "by": (
                f"the built-in role {built_in}: "
                + (
                    "each of those volunteers gets it, with its permissions"
                    if holders
                    else "nobody gets it, because nobody holds the custom role"
                )
            ),
            "confirm": f"Yes, replace {role.label} by {built_in}",
        }


class RoleDeleteView(RoleEditGate, _SetupDeleteMixin, ConfirmDeleteView):
    """Custom roles only: the built-in roles (with a permission, or the referee role) stay."""

    model = Role
    lookup = {"permission": "", "is_referee": False}
    noun = "volunteer role"

    def get_confirm_warning(self):
        return f"This also deletes {self.object.assignments.count()} assignment(s) of this role."


class _PastEventMixin:
    """Past tournaments live on the Settings tab of Volunteer applications."""

    noun = "past tournament"

    def get_success_url(self):
        return self.url("tournament:applications_settings")


class PastEventCreateView(_PastEventMixin, _SetupFormMixin, CreateView):
    form_class = VolunteerEventForm
    model = VolunteerEvent
    submit_label = "Create"


class PastEventUpdateView(_PastEventMixin, _SetupFormMixin, UpdateView):
    form_class = VolunteerEventForm
    model = VolunteerEvent


class PastEventDeleteView(_PastEventMixin, _SetupDeleteMixin, ConfirmDeleteView):
    model = VolunteerEvent

    def get_confirm_warning(self):
        return f"{self.object.volunteers.count()} volunteer(s) have this past tournament ticked."
