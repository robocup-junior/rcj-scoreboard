"""Volunteer manager views. Host-only throughout: these rows hold personal data."""

import logging
from datetime import UTC, datetime
from functools import cached_property

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, F, Prefetch, Q
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.views import View
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, FormView, UpdateView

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
from core.models import (
    League,
    Volunteer,
    VolunteerAssignment,
    VolunteerEvent,
    VolunteerRole,
    VolunteerRolePreference,
)
from core.nav import NextUrlMixin, safe_next_url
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


def auto_label(auto_type: str | None) -> str:
    """What "Auto" currently means for one volunteer, e.g. ``Auto (Rescue)``."""
    return f"Auto ({League.Type(auto_type).label})" if auto_type else "Auto"


class _VolunteerScopedMixin(HostRequiredMixin):
    @cached_property
    def volunteer(self) -> Volunteer:
        # Scoped to the URL tournament so a foreign volunteer pk 404s.
        return get_object_or_404(
            self.tournament.volunteers.with_league_types(), pk=self.kwargs["pk"]
        )

    def get_object(self, queryset=None):
        return self.volunteer


class VolunteerListView(HostRequiredMixin, ListView):
    template_name = "volunteer/list.html"
    context_object_name = "volunteers"

    @cached_property
    def filters(self) -> dict:
        get = self.request.GET
        return {
            "q": get.get("q", "").strip(),
            "league_type": get.get("league_type", ""),
            "role": _int_or_none(get.get("role")),
            # The wish is the list you staff *from*; the assignment, who already holds it.
            "role_mode": "assigned" if get.get("role_mode") == "assigned" else "wished",
            "unassigned": get.get("unassigned") == "1",
        }

    def get_queryset(self):
        filters = self.filters
        qs = (
            self.tournament.volunteers.with_league_types()
            .prefetch_related(
                Prefetch(
                    "role_preferences",
                    queryset=VolunteerRolePreference.objects.select_related("role__league"),
                ),
                "assignments__role__league",
            )
            .annotate(experience_count=Count("experience", distinct=True))
        )
        if filters["q"]:
            query = filters["q"]
            qs = qs.filter(
                Q(first_name__icontains=query)
                | Q(last_name__icontains=query)
                | Q(email__icontains=query)
                | Q(external_id__iexact=query)
            )
        if filters["league_type"] in League.Type.values:
            qs = qs.filter(effective_league_type=filters["league_type"])
        elif filters["league_type"] == "none":
            qs = qs.filter(effective_league_type__isnull=True)
        if filters["role"] is not None:
            if filters["role_mode"] == "assigned":
                qs = qs.filter(assignments__role_id=filters["role"])
            else:
                qs = qs.filter(role_preferences__role_id=filters["role"])
        if filters["unassigned"]:
            qs = qs.filter(assignments__isnull=True)
        # Pre-sorted by league type so a host works through one family at a time;
        # nulls_last pinned so SQLite and PostgreSQL agree on where the unsorted go.
        return qs.distinct().order_by(
            F("effective_league_type").asc(nulls_last=True), "last_name", "first_name", "id"
        )

    @cached_property
    def layout(self) -> str:
        return "grid" if self.request.GET.get("view") == "grid" else "table"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["filters"] = self.filters
        ctx["filter_roles"] = list(self.tournament.volunteer_roles.select_related("league"))
        ctx["filter_league_types"] = League.Type.choices
        ctx["layout"] = self.layout
        ctx["layout_queries"] = self.layout_queries()
        for volunteer in ctx["volunteers"]:
            # Read off the prefetch so the inline role checkboxes can tick themselves.
            volunteer.assigned_role_ids = [a.role_id for a in volunteer.assignments.all()]
            volunteer.auto_label = auto_label(volunteer.auto_league_type)
        if self.layout == "grid":
            ctx["grid_groups"] = grid_groups(
                self.tournament.leagues.all(),
                ctx["filter_roles"],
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


def grid_groups(leagues, roles, *, league_type="", volunteers=()) -> list[dict]:
    """Grid column groups: general roles first, then each league that has roles.

    Filtered to one league type, the other types' leagues drop out, unless a listed
    volunteer wished for or holds one of their roles: hiding those would hide data.
    """
    roles_by_league: dict[int | None, list] = {}
    for role in roles:
        roles_by_league.setdefault(role.league_id, []).append(role)
    used = {
        link.role.league_id
        for volunteer in volunteers
        for link in (*volunteer.role_preferences.all(), *volunteer.assignments.all())
    }
    groups = []
    if None in roles_by_league:
        groups.append({"label": "General", "league": None, "roles": roles_by_league[None]})
    for league in leagues:
        if league.pk not in roles_by_league:
            continue
        other_type = league_type in League.Type.values and league.league_type != league_type
        if other_type and league.pk not in used:
            continue
        groups.append(
            {"label": league_label(league), "league": league, "roles": roles_by_league[league.pk]}
        )
    return groups


def grid_cells(volunteer, groups) -> list[dict]:
    """One cell per role column, in column order, read off the list view's prefetches."""
    wished_rank = {pref.role_id: pref.rank for pref in volunteer.role_preferences.all()}
    assigned_roles = set(volunteer.assigned_role_ids)
    return [
        {
            "pk": role.pk,
            "label": role.label,
            "checked": role.pk in assigned_roles,
            "rank": wished_rank.get(role.pk),
            "group_start": index == 0,
        }
        for group in groups
        for index, role in enumerate(group["roles"])
    ]


def assignment_stats(tournament) -> dict:
    """How far the staffing has got: headline counts, then assignments per role.

    Always over the whole tournament, never the filtered page: the point is to see what
    is left to do, and a filter would hide exactly that.
    """
    per_volunteer = list(
        tournament.volunteers.annotate(role_count=Count("assignments")).values_list(
            "role_count", flat=True
        )
    )
    roles = (
        tournament.volunteer_roles.annotate(volunteer_count=Count("assignments"))
        .order_by("position", "name")
        .values("league_id", "name", "volunteer_count")
    )
    roles_by_league: dict[int | None, list] = {}
    for role in roles:
        roles_by_league.setdefault(role["league_id"], []).append(role)

    groups = [
        {"label": league_label(league), "roles": roles_by_league.get(league.pk, [])}
        for league in tournament.leagues.order_by("order", "name")
    ]
    if None in roles_by_league:
        groups.append({"label": "General roles", "roles": roles_by_league[None]})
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

        valid_types = {"", *League.Type.values}
        for volunteer in volunteers:
            if request.POST.get(f"row_type_{volunteer.pk}", "") not in valid_types:
                return self.respond(
                    request, f"Unknown league type for {volunteer.full_name}.", ok=False
                )

        role_pks = set(self.tournament.volunteer_roles.values_list("pk", flat=True))
        with transaction.atomic():
            for volunteer in volunteers:
                league_type = request.POST.get(f"row_type_{volunteer.pk}", "")
                if volunteer.league_type != league_type:
                    volunteer.league_type = league_type
                    volunteer.save(update_fields=["league_type"])
                # Absent means "no roles": clearing the last one must actually clear it.
                VolunteerAssignment.sync(
                    volunteer,
                    {
                        int(pk)
                        for pk in request.POST.getlist(f"row_roles_{volunteer.pk}")
                        if pk.isdigit() and int(pk) in role_pks
                    },
                )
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
        ctx["auto_label"] = auto_label(volunteer.auto_league_type)
        ctx["experience"] = volunteer.experience.all()
        ctx["role_preferences"] = volunteer.role_preferences.select_related("role__league")
        ctx["assignments"] = volunteer.assignments.select_related("role__league")
        return ctx


class _VolunteerFormMixin(FormPageMixin, NextUrlMixin, HostRequiredMixin):
    form_class = VolunteerForm
    template_name = "volunteer/form.html"

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tournament": self.tournament}

    def form_valid(self, form):
        with transaction.atomic():
            self.object = form.save()
            form.sync_related(self.object)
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
        return "Their preferences, assignments and ticked experience go with them."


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
    )

    def post(self, request, *args, **kwargs):
        # Popped up front: every outcome (success or failure) consumes the stash.
        stash = request.session.pop(_session_key_for(self.tournament), None)
        if not stash:
            return self.fail("Import session expired; please re-upload your CSV.")

        row = None
        self.created_roles = 0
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

        if data["experience_pks"]:
            volunteer.experience.set(data["experience_pks"])
        if data["role_pref_specs"]:
            VolunteerRolePreference.sync(
                volunteer, (self.role_pk(spec) for spec in data["role_pref_specs"])
            )
        # Who actually works where is decided in the scoreboard, so a re-import of the
        # registration export never touches assignments a host already made.
        if creating and data["assigned_role_specs"]:
            VolunteerAssignment.sync(
                volunteer, (self.role_pk(spec) for spec in data["assigned_role_specs"])
            )

    def ensure_roles(self, rows) -> dict[tuple, int]:
        """Roles named in the file but missing here are created, not rejected.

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

    def role_pk(self, spec) -> int:
        return spec["pk"] or self.role_pks[(spec["league_pk"], spec["name"].lower())]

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
    """One name ticked across several leagues becomes one role per league."""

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


class VolunteerRoleDeleteView(_SetupDeleteMixin, ConfirmDeleteView):
    model = VolunteerRole
    noun = "volunteer role"

    def get_confirm_warning(self):
        return (
            f"This also deletes {self.object.preferences.count()} preference(s) and "
            f"{self.object.assignments.count()} assignment(s) referencing this role."
        )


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
