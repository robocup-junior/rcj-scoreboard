"""Volunteer manager views: the volunteer list, inline role assignment and the
volunteer forms. Host-only throughout: these rows hold personal data. The CSV
import lives in ``core.views.volunteer_import``, roles and events setup in
``core.views.volunteer_setup``."""

import logging
from collections import Counter
from functools import cached_property

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, IntegerField, Q, Value, When
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.views import View
from django.views.generic import ListView
from django.views.generic.edit import CreateView, UpdateView

from core.forms.volunteer import (
    VolunteerForm,
)
from core.mixins import CapabilityRequiredMixin
from core.models import League, Volunteer
from core.roles import ROLES, Cap
from core.volunteers.builtin_roles import (
    assign_roles,
    assigned_tokens,
    grantable_keys,
    group_options,
    holding,
    notify_grant,
    role_options,
    without_roles,
)
from core.volunteers.models import in_discipline
from core.web.crud import ConfirmDeleteView, FormPageMixin
from core.web.nav import NextUrlMixin, safe_next_url

logger = logging.getLogger(__name__)


class _VolunteerManagerMixin(CapabilityRequiredMixin):
    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE


def _session_key_for(tournament) -> str:
    return f"volunteer_import:{tournament.pk}"


def _notify(request, granted) -> None:
    """Mail each ``(volunteer, newly granted staff keys)`` pair's account."""
    for volunteer, keys in granted:
        if keys:
            labels = [ROLES[key].label for key in keys]
            notify_grant(request, volunteer.user, volunteer.tournament, labels)


class _VolunteerScopedMixin(_VolunteerManagerMixin):
    @cached_property
    def volunteer(self) -> Volunteer:
        # Scoped to the URL tournament so a foreign volunteer pk 404s.
        return get_object_or_404(self.tournament.volunteers, pk=self.kwargs["pk"])

    def get_object(self, queryset=None):
        return self.volunteer


# The sports that have a volunteers page of their own, and its URL name.
SPORT_LIST_URLS = {
    League.Type.RESCUE: "rescue:volunteers",
    League.Type.SOCCER: "soccer:volunteers",
}


def _sport(value) -> str:
    """``value`` if a sport has its own volunteers page, else "" (the whole tournament)."""
    return value if value in SPORT_LIST_URLS else ""


def sport_options(tournament, sport: str) -> list:
    """The roles of a sport's page: that sport's and the general ones (all without a sport)."""
    options = role_options(tournament)
    return [option for option in options if option.league_type in ("", sport)] if sport else options


def editable_options(tournament, sport: str, *, is_host: bool) -> list:
    """The roles a page may show and set. On a sport's page committee roles stay with
    hosts, as on Users & roles."""
    options = sport_options(tournament, sport)
    if not sport or is_host:
        return options
    return [option for option in options if not (option.builtin and ROLES[option.token].committee)]


class _VolunteerAccessMixin(_VolunteerManagerMixin):
    """The volunteer manager's capability on every volunteer page; on a sport's page
    ``volunteers.manage`` in that sport instead (its committee, besides hosts)."""

    sport = ""

    def setup(self, request, *args, **kwargs):
        super().setup(request, *args, **kwargs)
        self.capability_sport = self.sport or None

    def required_cap(self, method: str) -> Cap:
        return Cap.VOLUNTEERS_MANAGE if self.sport else super().required_cap(method)

    @cached_property
    def is_host(self) -> bool:
        # Only hosts and admins hold the tournament-wide capabilities.
        return Cap.TOURNAMENT_VOLUNTEERS_MANAGE in self.staff.caps()

    @cached_property
    def options(self):
        return editable_options(self.tournament, self.sport, is_host=self.is_host)

    @cached_property
    def list_url(self) -> str:
        return self.url(SPORT_LIST_URLS.get(self.sport, "tournament:volunteer_list"))


class VolunteerListView(_VolunteerAccessMixin, ListView):
    template_name = "volunteer/list.html"
    context_object_name = "volunteers"

    @cached_property
    def filters(self) -> dict:
        get = self.request.GET
        known_roles = {option.token for option in self.options}
        roles = [r for r in dict.fromkeys(get.getlist("role")) if r in known_roles]
        valid_types = {*League.Type.values, "none"}
        types = (
            [self.sport]
            if self.sport
            else [t for t in dict.fromkeys(get.getlist("league_type")) if t in valid_types]
        )
        return {
            "q": get.get("q", "").strip(),
            # Several may be picked (pick lists); empty means all. The single-value keys are
            # kept for the grid and the old links: set only when exactly one is picked.
            "league_types": types,
            "league_type": types[0] if len(types) == 1 else "",
            "roles": roles,
            "role": roles[0] if len(roles) == 1 else "",
            "unassigned": get.get("unassigned") == "1",
        }

    def get_queryset(self):
        filters = self.filters
        qs = self.tournament.volunteers.annotate(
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
        if filters["league_types"]:
            wanted = Q(pk__in=[])
            for kind in filters["league_types"]:
                if kind == "none":
                    wanted |= Q(league_type="")
                else:
                    wanted |= Q(
                        pk__in=in_discipline(self.tournament.volunteers.all(), kind).values("pk")
                    )
            qs = qs.filter(wanted)
        if filters["roles"]:
            held_pks = set()
            for token in filters["roles"]:
                held_pks |= set(
                    holding(self.tournament.volunteers.all(), self.tournament, token).values_list(
                        "pk", flat=True
                    )
                )
            qs = qs.filter(pk__in=held_pks)
        if filters["unassigned"]:
            qs = without_roles(qs, self.tournament)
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
        return "grid" if self.request.GET.get("view") == "grid" else "table"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["is_host"] = self.is_host
        ctx["sport"] = self.sport
        ctx["sport_label"] = League.Type(self.sport).label if self.sport else ""
        ctx["list_url"] = self.list_url
        ctx["assign_url"] = self.url("tournament:volunteer_inline_assign") + (
            f"?sport={self.sport}" if self.sport else ""
        )
        ctx["filters"] = self.filters
        ctx["filter_roles"] = self.options
        ctx["filter_league_types"] = League.Type.ordered_choices()
        ctx["discipline_pick"] = [*League.Type.ordered_choices(), ("none", "Not set")]
        ctx["role_pick"] = [(o.token, o.label) for o in self.options]
        ctx["layout"] = self.layout
        ctx["layout_queries"] = self.layout_queries()
        tokens = assigned_tokens(self.tournament, ctx["volunteers"])
        for volunteer in ctx["volunteers"]:
            # Read off one query per source so the inline checkboxes can tick themselves.
            volunteer.assigned_tokens = tokens[volunteer.pk]
            # The staff roles this row is rendered with: posted back so a save only
            # changes what the host saw (see VolunteerInlineAssignView).
            volunteer.shown_staff = sorted(volunteer.assigned_tokens & ROLES.keys())
            volunteer.role_summary = [
                option.label for option in self.options if option.token in volunteer.assigned_tokens
            ]
        if self.layout == "grid":
            ctx["grid_groups"] = grid_groups(
                self.tournament.leagues.all(),
                self.options,
                league_type=self.filters["league_type"],
                volunteers=ctx["volunteers"],
            )
            for volunteer in ctx["volunteers"]:
                volunteer.grid_cells = grid_cells(volunteer, ctx["grid_groups"])
        ctx.update(assignment_stats(self.tournament, sport=self.sport))
        return ctx

    def layout_queries(self) -> dict[str, str]:
        """The current filters under each layout, so switching keeps what was filtered."""
        queries = {}
        for layout in ("table", "grid"):
            params = self.request.GET.copy()
            params.pop("view", None)
            if layout == "grid":
                params["view"] = "grid"
            queries[layout] = params.urlencode()
        return queries


class _SportVolunteerListView(VolunteerListView):
    """A sport's volunteers page: ``volunteers.manage`` in that sport, declared on the class
    so the route's gate is visible without a request."""

    required_caps = Cap.VOLUNTEERS_MANAGE


class RescueVolunteerListView(_SportVolunteerListView):
    sport = capability_sport = League.Type.RESCUE


class SoccerVolunteerListView(_SportVolunteerListView):
    sport = capability_sport = League.Type.SOCCER


def grid_groups(leagues, options, *, league_type="", volunteers=()) -> list:
    """Grid column groups: built-in roles, general roles, then each league that has roles.

    Filtered to one league type, the other types' leagues drop out, unless a listed
    volunteer holds one of their roles: hiding those would hide data.
    """
    held = {token for volunteer in volunteers for token in volunteer.assigned_tokens}
    hide_others = league_type in League.Type.values
    return [
        group
        for group in group_options(options, leagues)
        if group.league is None
        or not hide_others
        or group.league.league_type == league_type
        or any(option.token in held for option in group.options)
    ]


def grid_cells(volunteer, groups) -> list[dict]:
    """One cell per role column, in column order."""
    return [
        {
            "token": role.token,
            "label": role.label,
            "checked": role.token in volunteer.assigned_tokens,
            "group_start": index == 0,
        }
        for group in groups
        for index, role in enumerate(group.options)
    ]


def assignment_stats(tournament, sport="") -> dict:
    """Staffing counts over the whole tournament (on a sport's page, the whole sport), never
    the filtered page, so a filter cannot hide what is left to do. Built-in roles count too.
    """
    volunteers = tournament.volunteers.only("pk", "user_id")
    leagues = tournament.leagues.all()
    options = sport_options(tournament, sport)
    if sport:
        volunteers = in_discipline(volunteers, sport)
        leagues = leagues.filter(league_type=sport)
    held = assigned_tokens(tournament, volunteers)
    per_volunteer = [len(tokens) for tokens in held.values()]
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
            "volunteers": len(per_volunteer),
            "assignments": sum(per_volunteer),
            "without_role": sum(1 for count in per_volunteer if count == 0),
            "several_roles": sum(1 for count in per_volunteer if count >= 2),
        },
        "stats_groups": groups,
    }


class VolunteerInlineAssignView(_VolunteerAccessMixin, View):
    """Save the per-row league type and roles from the table or the grid.

    The browser autosaves one row at a time and wants JSON (``X-Requested-With: fetch``);
    a plain form POST redirects back to the list as the host left it, with a flash.

    Posted from a sport's page (``?sport=`` on the action URL), it only touches the roles
    that page shows: the volunteer keeps any other sport's roles. A non-host (the sport's
    committee) only reaches volunteers of that sport.
    """

    http_method_names = ["post", "options"]

    @cached_property
    def sport(self) -> str:
        return _sport(self.request.GET.get("sport", ""))

    @cached_property
    def editable(self) -> set[str]:
        return {option.token for option in self.options}

    def post(self, request, *args, **kwargs):
        row_pks = [pk for pk in request.POST.getlist("row") if pk.isdigit()]
        rows = self.tournament.volunteers.filter(pk__in=row_pks)
        if not self.is_host:
            rows = in_discipline(rows, self.sport)
        volunteers = list(rows)
        if not volunteers:
            return self.respond(request, "Nothing to save.", ok=False)

        types = {v.pk: request.POST.get(f"row_type_{v.pk}", "") for v in volunteers}
        valid_types = {"", *League.Type.values}
        for volunteer in volunteers:
            if types[volunteer.pk] not in valid_types:
                return self.respond(
                    request,
                    f"Unknown choice of Soccer, Rescue or OnStage for {volunteer.full_name}.",
                    ok=False,
                )
            if not self.is_host and types[volunteer.pk] != volunteer.league_type:
                # A committee changes roles, preserving even a secondary helper's primary type.
                return self.respond(
                    request,
                    f"Only organizers can move {volunteer.full_name} out of {self.sport}.",
                    ok=False,
                )

        held = assigned_tokens(self.tournament, volunteers)
        grantable = grantable_keys(request.user, self.tournament)
        granted = []
        try:
            with transaction.atomic():
                granted = [self.save_row(v, types[v.pk], held[v.pk], grantable) for v in volunteers]
        except ValidationError as exc:
            return self.respond(request, " ".join(exc.messages), ok=False)
        except IntegrityError:
            return self.respond(
                request,
                "Could not save: a role or volunteer changed in the meantime. Reload the page.",
                ok=False,
            )
        _notify(request, granted)
        logger.info(
            "volunteer_inline_assign",
            extra={
                "tournament_id": self.tournament.pk,
                "actor_email": request.user.email,
                "row_count": len(volunteers),
            },
        )
        if len(volunteers) == 1:
            message = f"Saved {volunteers[0].full_name}."
        else:
            message = f"Saved {len(volunteers)} row(s)."
        return self.respond(request, message, ok=True)

    def save_row(self, volunteer, league_type: str, held: set[str], grantable) -> tuple:
        """Write one row's league type and roles; returns ``(volunteer, newly granted keys)``.

        ``held`` is what the volunteer holds now: roles this page doesn't show carry over.
        """
        posted = self.request.POST
        if volunteer.league_type != league_type:
            volunteer.set_disciplines([league_type])
            volunteer.save(update_fields=["league_type", "disciplines"])
        # Absent means "no roles": clearing the last one must actually clear it.
        wanted = (held - self.editable) | (
            set(posted.getlist(f"row_roles_{volunteer.pk}")) & self.editable
        )
        # The staff roles this row displayed: only a change against those is meant, so a
        # stale page never revokes what another tab granted since.
        shown = {t for t in posted.getlist(f"shown_{volunteer.pk}") if t in ROLES}
        keys = assign_roles(
            volunteer, wanted, granted_by=self.request.user, shown=shown, grantable=grantable
        )
        return volunteer, keys

    def respond(self, request, message: str, *, ok: bool):
        if request.headers.get("X-Requested-With") == "fetch":
            # The counts move with every save, so hand back fresh markup for them.
            stats = render_to_string(
                "volunteer/_stats.html",
                assignment_stats(self.tournament, sport=self.sport),
                request=request,
            )
            return JsonResponse(
                {"ok": ok, "message": message, "stats": stats}, status=200 if ok else 400
            )
        (messages.success if ok else messages.error)(request, message)
        back = self.list_url
        query = request.POST.get("query", "")
        return redirect(f"{back}?{query}" if query else back)


class _VolunteerFormMixin(FormPageMixin, NextUrlMixin, _VolunteerManagerMixin):
    form_class = VolunteerForm
    template_name = "volunteer/form.html"

    def get_form_kwargs(self):
        return {
            **super().get_form_kwargs(),
            "tournament": self.tournament,
            "actor": self.request.user,
        }

    def form_valid(self, form):
        try:
            with transaction.atomic():
                self.object = form.save()
                granted = form.sync_related(self.object, granted_by=self.request.user)
        except ValidationError as exc:
            form.add_error("assigned_roles", exc)
            return self.form_invalid(form)
        _notify(self.request, [(self.object, granted)])
        if warning := form.discipline_warning():
            messages.warning(self.request, warning)
        return redirect(self.get_success_url())

    def get_success_url(self):
        # Saving returns to whatever page sent the host here (the filtered list); there is no
        # separate detail page (DET-1): the edit page is the one page of a volunteer.
        return safe_next_url(self.request) or self.url("tournament:volunteer_list")

    def get_cancel_url(self):
        return safe_next_url(self.request) or self.url("tournament:volunteer_list")


class VolunteerCreateView(_VolunteerFormMixin, CreateView):
    submit_label = "Create"

    def get_form_title(self):
        return "New volunteer"


class VolunteerUpdateView(_VolunteerFormMixin, _VolunteerScopedMixin, UpdateView):
    def get_form_title(self):
        return f"Edit volunteer: {self.object.full_name}"


class VolunteerDeleteView(_VolunteerScopedMixin, ConfirmDeleteView):
    def get_success_url(self):
        return self.url("tournament:volunteer_list")

    def get_confirm_heading(self):
        return f"Delete volunteer {self.object.full_name}?"

    def get_confirm_warning(self):
        return (
            "Their preferences, assignments and ticked experience go with them. Staff "
            "roles stay with their sign-in account: remove those under Volunteer Accounts."
        )
