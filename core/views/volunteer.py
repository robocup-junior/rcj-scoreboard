"""Volunteer manager views. Host-only throughout: these rows hold personal data."""

import logging
from datetime import UTC, datetime
from functools import cached_property

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, IntegerField, Q, Value, When
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.views import View
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, FormView, UpdateView

from core.builtin_roles import (
    BUILTIN_GROUP,
    assign_roles,
    assigned_tokens,
    holding,
    merge_into_builtin,
    notify_grant,
    release_volunteer,
    role_options,
    sync_referee,
    without_roles,
)
from core.crud import ConfirmDeleteView, FormPageMixin
from core.csv_import_volunteer import (
    CSV_TEMPLATE_HEADER,
    csv_template,
    new_role_specs,
    parse_volunteers_csv,
)
from core.forms.team import CsvUploadForm
from core.forms.volunteer import (
    VolunteerEventForm,
    VolunteerForm,
    VolunteerRoleCreateForm,
    VolunteerRoleForm,
    league_label,
)
from core.mixins import HostRequiredMixin
from core.models import League, Volunteer, VolunteerEvent, VolunteerRole
from core.nav import NextUrlMixin, safe_next_url
from core.roles import BUILTIN_VOLUNTEER_ROLES, ROLES
from core.views.team_import import failure_reason

logger = logging.getLogger(__name__)

DUPLICATE_REASON = "a duplicate email or another constraint collision"


def _session_key_for(tournament) -> str:
    return f"volunteer_import:{tournament.pk}"


def _int_or_none(value):
    try:
        return int(value)
    except TypeError, ValueError:
        return None


BUILTIN_GROUP_LABEL = "Built-in roles"


def notify_granted(request, volunteer, role_keys) -> None:
    for key in role_keys:
        notify_grant(request, volunteer.user, volunteer.tournament, ROLES[key].label)


class _VolunteerScopedMixin(HostRequiredMixin):
    @cached_property
    def volunteer(self) -> Volunteer:
        # Scoped to the URL tournament so a foreign volunteer pk 404s.
        return get_object_or_404(self.tournament.volunteers, pk=self.kwargs["pk"])

    def get_object(self, queryset=None):
        return self.volunteer


class VolunteerListView(HostRequiredMixin, ListView):
    template_name = "volunteer/list.html"
    context_object_name = "volunteers"

    @cached_property
    def options(self):
        return role_options(self.tournament)

    @cached_property
    def filters(self) -> dict:
        get = self.request.GET
        role = get.get("role", "")
        return {
            "q": get.get("q", "").strip(),
            "league_type": get.get("league_type", ""),
            "role": role if role in {option.token for option in self.options} else "",
            "unassigned": get.get("unassigned") == "1",
        }

    def get_queryset(self):
        filters = self.filters
        qs = self.tournament.volunteers.prefetch_related("assignments__role__league").annotate(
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
        if filters["league_type"] in League.Type.values:
            qs = qs.filter(league_type=filters["league_type"])
        elif filters["league_type"] == "none":
            qs = qs.filter(league_type="")
        if filters["role"]:
            qs = holding(qs, self.tournament, filters["role"])
        if filters["unassigned"]:
            qs = without_roles(qs, self.tournament)
        # Pre-sorted by league type so a host works through one family at a time; those
        # with none set come last.
        not_set = Case(
            When(league_type="", then=Value(1)), default=Value(0), output_field=IntegerField()
        )
        return qs.distinct().order_by(not_set, "league_type", "last_name", "first_name", "id")

    @cached_property
    def layout(self) -> str:
        return "grid" if self.request.GET.get("view") == "grid" else "table"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["filters"] = self.filters
        ctx["filter_roles"] = self.options
        ctx["filter_league_types"] = League.Type.choices
        ctx["layout"] = self.layout
        ctx["layout_queries"] = self.layout_queries()
        tokens = assigned_tokens(self.tournament, ctx["volunteers"])
        for volunteer in ctx["volunteers"]:
            # Read off one query per source so the inline checkboxes can tick themselves.
            volunteer.assigned_tokens = tokens[volunteer.pk]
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
        ctx.update(assignment_stats(self.tournament))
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


def grid_groups(leagues, options, *, league_type="", volunteers=()) -> list[dict]:
    """Grid column groups: built-in roles, general roles, then each league that has roles.

    Filtered to one league type, the other types' leagues drop out, unless a listed
    volunteer holds one of their roles: hiding those would hide data.
    """
    options = list(options)
    by_group: dict[int | str | None, list] = {}
    for option in options:
        by_group.setdefault(option.group_key, []).append(option)
    league_of = {option.token: option.group_key for option in options}
    used = {
        league_of[token]
        for volunteer in volunteers
        for token in volunteer.assigned_tokens
        if token in league_of
    }
    groups = []
    if BUILTIN_GROUP in by_group:
        groups.append(
            {"label": BUILTIN_GROUP_LABEL, "league": None, "roles": by_group[BUILTIN_GROUP]}
        )
    if None in by_group:
        groups.append({"label": "General", "league": None, "roles": by_group[None]})
    for league in leagues:
        if league.pk not in by_group:
            continue
        other_type = league_type in League.Type.values and league.league_type != league_type
        if other_type and league.pk not in used:
            continue
        groups.append(
            {"label": league_label(league), "league": league, "roles": by_group[league.pk]}
        )
    return groups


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
        for index, role in enumerate(group["roles"])
    ]


def assignment_stats(tournament) -> dict:
    """How far the staffing has got: headline counts, then assignments per role.

    Always over the whole tournament, never the filtered page: the point is to see what
    is left to do, and a filter would hide exactly that. Built-in roles count too.
    """
    options = role_options(tournament)
    held = assigned_tokens(tournament, tournament.volunteers.only("pk", "user_id"))
    per_volunteer = [len(tokens) for tokens in held.values()]
    counts = {option.token: 0 for option in options}
    for tokens in held.values():
        for token in tokens:
            if token in counts:
                counts[token] += 1
    by_group: dict[int | str | None, list] = {}
    for option in options:
        by_group.setdefault(option.group_key, []).append(
            {"name": option.name, "volunteer_count": counts[option.token]}
        )

    groups = []
    if BUILTIN_GROUP in by_group:
        groups.append({"label": BUILTIN_GROUP_LABEL, "roles": by_group[BUILTIN_GROUP]})
    groups += [
        {"label": league_label(league), "roles": by_group.get(league.pk, [])}
        for league in tournament.leagues.order_by("order", "name")
    ]
    if None in by_group:
        groups.append({"label": "General roles", "roles": by_group[None]})
    return {
        "stats_totals": {
            "volunteers": len(per_volunteer),
            "assignments": sum(per_volunteer),
            "without_role": sum(1 for count in per_volunteer if count == 0),
            "several_roles": sum(1 for count in per_volunteer if count >= 2),
        },
        "stats_groups": groups,
    }


class VolunteerInlineAssignView(HostRequiredMixin, View):
    """Save the per-row league type and roles straight from the table or the grid.

    The table autosaves: the browser posts one row at a time and wants JSON back, so a
    slow save never interrupts typing elsewhere. A form POST (no JS) still works and
    redirects, with a flash, to the list exactly as the host left it.
    """

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        row_pks = [pk for pk in request.POST.getlist("row") if pk.isdigit()]
        volunteers = list(self.tournament.volunteers.filter(pk__in=row_pks))
        if not volunteers:
            return self.respond(request, "Nothing to save.", ok=False)

        types = {v.pk: request.POST.get(f"row_type_{v.pk}", "") for v in volunteers}
        valid_types = {"", *League.Type.values}
        for volunteer in volunteers:
            if types[volunteer.pk] not in valid_types:
                return self.respond(
                    request, f"Unknown league type for {volunteer.full_name}.", ok=False
                )

        tokens = {option.token for option in role_options(self.tournament)}
        granted = []
        try:
            with transaction.atomic():
                for volunteer in volunteers:
                    if volunteer.league_type != types[volunteer.pk]:
                        volunteer.league_type = types[volunteer.pk]
                        volunteer.save(update_fields=["league_type"])
                    # Absent means "no roles": clearing the last one must actually clear it.
                    wanted = {
                        token
                        for token in request.POST.getlist(f"row_roles_{volunteer.pk}")
                        if token in tokens
                    }
                    keys = assign_roles(volunteer, wanted, granted_by=request.user)
                    granted.append((volunteer, keys))
        except ValidationError as exc:
            return self.respond(request, " ".join(exc.messages), ok=False)
        for volunteer, keys in granted:
            notify_granted(request, volunteer, keys)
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

    def respond(self, request, message: str, *, ok: bool):
        if request.headers.get("X-Requested-With") == "fetch":
            # The counts move with every save, so hand back fresh markup for them.
            stats = render_to_string(
                "volunteer/_stats.html", assignment_stats(self.tournament), request=request
            )
            return JsonResponse(
                {"ok": ok, "message": message, "stats": stats}, status=200 if ok else 400
            )
        (messages.success if ok else messages.error)(request, message)
        back = self.url("tournament:volunteer_list")
        query = request.POST.get("query", "")
        return redirect(f"{back}?{query}" if query else back)


class VolunteerDetailView(NextUrlMixin, _VolunteerScopedMixin, TemplateView):
    template_name = "volunteer/detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        volunteer = self.volunteer
        ctx["volunteer"] = volunteer
        ctx["experience"] = volunteer.experience.all()
        held = assigned_tokens(self.tournament, [volunteer])[volunteer.pk]
        ctx["roles"] = [option for option in role_options(self.tournament) if option.token in held]
        return ctx


class _VolunteerFormMixin(FormPageMixin, NextUrlMixin, HostRequiredMixin):
    form_class = VolunteerForm
    template_name = "volunteer/form.html"

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tournament": self.tournament}

    def form_valid(self, form):
        try:
            with transaction.atomic():
                self.object = form.save()
                granted = form.sync_related(self.object, granted_by=self.request.user)
        except ValidationError as exc:
            form.add_error("assigned_roles", exc)
            return self.form_invalid(form)
        notify_granted(self.request, self.object, granted)
        return redirect(self.get_success_url())

    def get_success_url(self):
        # Saving returns to whatever page sent the host here (the filtered list, a
        # detail page); only an unlinked save falls through to the detail page.
        return safe_next_url(self.request) or self.url(
            "tournament:volunteer_detail", pk=self.object.pk
        )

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
            "Their preferences, assignments and ticked experience go with them. They leave "
            "the referee roster (kept there, inactive, if they already have matches). Staff "
            "roles stay with their login account: remove those under Users & roles."
        )

    def form_valid(self, form):
        with transaction.atomic():
            release_volunteer(self.object)
            return super().form_valid(form)


class VolunteerImportTemplateView(HostRequiredMixin, View):
    """The exact file the upload page expects, with one filled-in example row."""

    http_method_names = ["get", "head", "options"]

    def get(self, request, *args, **kwargs):
        response = HttpResponse(csv_template(self.tournament), content_type="text/csv")
        response["Content-Disposition"] = 'attachment; filename="volunteers-template.csv"'
        return response


class VolunteerImportUploadView(FormPageMixin, HostRequiredMixin, FormView):
    """Whole-file errors re-render the upload form; otherwise show the preview.

    Only a preview without row errors is stashed in the session for confirm.
    """

    form_class = CsvUploadForm
    template_name = "volunteer/import_upload.html"
    submit_label = "Upload and preview"

    def get_form_title(self):
        return "Import volunteers"

    def get_cancel_url(self):
        return self.url("tournament:volunteer_list")

    def get_context_data(self, **kwargs):
        return {**super().get_context_data(**kwargs), "csv_header": CSV_TEMPLATE_HEADER}

    def form_valid(self, form):
        parsed = parse_volunteers_csv(form.cleaned_data["csv_file"], self.tournament)
        if parsed.file_errors:
            return self.render_to_response(
                self.get_context_data(form=form, file_errors=parsed.file_errors)
            )

        has_errors = any(row.action == "error" for row in parsed.rows)
        if not has_errors:
            self.request.session[_session_key_for(self.tournament)] = {
                "tournament_pk": self.tournament.pk,
                "uploaded_at": datetime.now(UTC).isoformat(),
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
            "volunteer/import_preview.html",
            {
                **self.scope_context(),
                "rows": parsed.rows,
                "summary": parsed.summary,
                "has_errors": has_errors,
            },
        )


def _where(row) -> str:
    if row is None:
        return ""
    name = f"{row['data'].get('first_name', '')} {row['data'].get('last_name', '')}".strip()
    return f" at row {row['row_number']} ({name!r})"


class VolunteerImportConfirmView(HostRequiredMixin, View):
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
        # Popped up front: every outcome (success or failure) consumes the stash.
        stash = request.session.pop(_session_key_for(self.tournament), None)
        if not stash:
            return self.fail("Import session expired; please re-upload your CSV.")

        row = None
        self.created_roles = 0
        self.granted = []
        try:
            with transaction.atomic():
                self.role_pks = self.ensure_roles(stash["rows"])
                for row in stash["rows"]:
                    self.apply_row(row)
        except Volunteer.DoesNotExist:
            return self.fail(f"Import failed{_where(row)}: volunteer was deleted after preview.")
        except (IntegrityError, ValidationError) as exc:
            return self.fail(
                f"Import failed{_where(row)}: {failure_reason(exc, DUPLICATE_REASON)}. "
                "No rows were committed. Please re-upload your CSV."
            )

        for volunteer, keys in self.granted:
            notify_granted(request, volunteer, keys)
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
        return redirect(self.url("tournament:volunteer_list"))

    def apply_row(self, row):
        data = row["data"]
        creating = row["action"] == "create"
        if creating:
            volunteer = Volunteer(tournament=self.tournament)
        else:
            volunteer = Volunteer.objects.select_for_update().get(
                pk=row["existing_pk"], tournament=self.tournament
            )
        for field_name in self.SCALAR_FIELDS:
            value = data[field_name]
            if creating or value not in (None, ""):  # sparse update: blank cell = leave alone
                setattr(volunteer, field_name, value)
        volunteer.full_clean()
        volunteer.save()
        if not creating:
            sync_referee(volunteer)

        if data["experience_pks"]:
            volunteer.experience.set(data["experience_pks"])
        # Who actually works where is decided in the scoreboard, so a re-import of the
        # registration export never touches assignments a host already made.
        if creating and data["assigned_role_specs"]:
            keys = assign_roles(
                volunteer,
                {self.role_token(spec) for spec in data["assigned_role_specs"]},
                granted_by=self.request.user,
            )
            self.granted.append((volunteer, keys))

    def ensure_roles(self, rows) -> dict[tuple, int]:
        """Custom roles named in the file but missing here are created, not rejected.

        ``get_or_create`` because two previews can race on the same new role name.
        """
        pks = {}
        for spec in new_role_specs(rows):
            role, created = VolunteerRole.objects.get_or_create(
                tournament=self.tournament, league_id=spec["league_pk"], name=spec["name"]
            )
            self.created_roles += created
            pks[(spec["league_pk"], spec["name"].lower())] = role.pk
        return pks

    def role_token(self, spec) -> str:
        """A built-in role's key, or the custom role's pk as a string."""
        if spec["builtin"]:
            return spec["builtin"]
        return str(spec["pk"] or self.role_pks[(spec["league_pk"], spec["name"].lower())])

    def fail(self, message):
        logger.warning(
            "volunteer_import_confirm_failed",
            extra={"tournament_id": self.tournament.pk, "actor_email": self.request.user.email},
        )
        messages.error(self.request, message)
        return redirect(self.url("tournament:volunteer_import"))


class VolunteerSetupView(HostRequiredMixin, TemplateView):
    """The host-configurable vocabulary every volunteer form and import resolves against."""

    template_name = "volunteer/setup.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        # Leagues come from the tournament itself; this page only owns roles and events.
        ctx["leagues"] = self.tournament.leagues.all()
        ctx["builtin_roles"] = list(BUILTIN_VOLUNTEER_ROLES.values())
        ctx["volunteer_roles"] = self.tournament.volunteer_roles.select_related("league")
        ctx["volunteer_events"] = self.tournament.volunteer_events.all()
        return ctx


class _SetupObjectMixin(HostRequiredMixin):
    """Roles and past events: tournament-scoped rows that all return to the setup page."""

    model = None
    noun = ""

    def get_object(self, queryset=None):
        return get_object_or_404(self.model, pk=self.kwargs["pk"], tournament=self.tournament)

    def get_success_url(self):
        return self.url("tournament:volunteer_setup")


class _SetupFormMixin(FormPageMixin, _SetupObjectMixin):
    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tournament": self.tournament}

    def get_form_title(self):
        return f"Edit {self.noun}: {self.object}" if self.object else f"New {self.noun}"


class _SetupDeleteMixin(_SetupObjectMixin):
    def get_confirm_heading(self):
        return f"Delete {self.noun} {self.object}?"


class VolunteerRoleCreateView(FormPageMixin, _SetupObjectMixin, FormView):
    """A custom role: one name ticked across several leagues becomes one role per league."""

    form_class = VolunteerRoleCreateForm
    submit_label = "Create"

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tournament": self.tournament}

    def get_form_title(self):
        return "New volunteer role"

    def form_valid(self, form):
        roles = form.save()
        messages.success(self.request, f"Created {', '.join(role.label for role in roles)}.")
        return redirect(self.get_success_url())


class VolunteerRoleUpdateView(_SetupFormMixin, UpdateView):
    form_class = VolunteerRoleForm
    model = VolunteerRole
    noun = "volunteer role"

    def form_valid(self, form):
        key = form.cleaned_data.get("merge_into")
        if not key:
            return super().form_valid(form)
        # The stored role, not the form's edited copy: nothing else is saved on a replace.
        role = VolunteerRole.objects.select_related("league").get(pk=self.object.pk)
        label = role.label
        try:
            with transaction.atomic():
                granted = merge_into_builtin(role, key, granted_by=self.request.user)
        except ValidationError as exc:
            form.add_error("merge_into", exc)
            return self.form_invalid(form)
        for volunteer, keys in granted:
            notify_granted(self.request, volunteer, keys)
        messages.success(
            self.request,
            f"{label} replaced by {BUILTIN_VOLUNTEER_ROLES[key].label}; "
            f"{len(granted)} volunteer(s) holding it now hold the built-in role.",
        )
        return redirect(self.get_success_url())


class VolunteerRoleDeleteView(_SetupDeleteMixin, ConfirmDeleteView):
    """Custom roles only: the built-in roles belong to the app and are not stored here."""

    model = VolunteerRole
    noun = "volunteer role"

    def get_confirm_warning(self):
        return f"This also deletes {self.object.assignments.count()} assignment(s) of this role."


class VolunteerEventCreateView(_SetupFormMixin, CreateView):
    form_class = VolunteerEventForm
    model = VolunteerEvent
    noun = "past event"
    submit_label = "Create"


class VolunteerEventUpdateView(_SetupFormMixin, UpdateView):
    form_class = VolunteerEventForm
    model = VolunteerEvent
    noun = "past event"


class VolunteerEventDeleteView(_SetupDeleteMixin, ConfirmDeleteView):
    model = VolunteerEvent
    noun = "past event"

    def get_confirm_warning(self):
        return f"{self.object.volunteers.count()} volunteer(s) have this event ticked."
