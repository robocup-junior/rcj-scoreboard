"""Volunteer manager views. Host-only throughout: these rows hold personal data."""

import logging
from datetime import UTC, datetime
from functools import cached_property

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Count, F, OuterRef, Q, Subquery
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
    VolunteerRoleForm,
    league_label,
)
from core.mixins import HostRequiredMixin
from core.models import (
    League,
    Volunteer,
    VolunteerAssignment,
    VolunteerEvent,
    VolunteerLeaguePreference,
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
    def filters(self) -> dict:
        get = self.request.GET
        return {
            "q": get.get("q", "").strip(),
            "league_type": get.get("league_type", ""),
            "league": _int_or_none(get.get("league")),
            "role": _int_or_none(get.get("role")),
            "unassigned": get.get("unassigned") == "1",
        }

    def get_queryset(self):
        filters = self.filters
        qs = (
            self.tournament.volunteers.select_related("assigned_league")
            .prefetch_related(
                "league_preferences__league",
                "role_preferences__role__league",
                "assignments__role",
            )
            .annotate(
                experience_count=Count("experience", distinct=True),
                # The discipline the volunteer actually signed up for: their first
                # league choice. A subquery, because a join would multiply the rows.
                first_choice_type=Subquery(
                    VolunteerLeaguePreference.objects.filter(volunteer=OuterRef("pk"))
                    .order_by("rank")
                    .values("league__league_type")[:1]
                ),
            )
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
            qs = qs.filter(first_choice_type=filters["league_type"])
        elif filters["league_type"] == "none":
            qs = qs.filter(first_choice_type__isnull=True)
        if filters["role"] is not None:
            # The wish, not the assignment: this is the list you staff *from*.
            qs = qs.filter(role_preferences__role_id=filters["role"])
        if filters["unassigned"]:
            # Neither placed in a sub-league nor given a role: the people still to do.
            qs = qs.filter(assigned_league__isnull=True, assignments__isnull=True)
        if filters["league"] is not None:
            # Wanting a league, being given it, and holding a role in it all count.
            league_pk = filters["league"]
            qs = qs.filter(
                Q(assigned_league_id=league_pk)
                | Q(league_preferences__league_id=league_pk)
                | Q(role_preferences__role__league_id=league_pk)
                | Q(assignments__role__league_id=league_pk)
            )
        # Pre-sorted by discipline so a host works through one league type at a time;
        # nulls_last pinned so SQLite and PostgreSQL agree on where the unsorted go.
        return qs.distinct().order_by(
            F("first_choice_type").asc(nulls_last=True), "last_name", "first_name", "id"
        )

    @cached_property
    def layout(self) -> str:
        return "grid" if self.request.GET.get("view") == "grid" else "table"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["filters"] = self.filters
        ctx["filter_roles"] = self.tournament.volunteer_roles.select_related("league")
        ctx["filter_leagues"] = self.tournament.leagues.all()
        ctx["filter_league_types"] = League.Type.choices
        ctx["layout"] = self.layout
        ctx["layout_queries"] = self.layout_queries()
        for volunteer in ctx["volunteers"]:
            # Read off the prefetch so the inline role checkboxes can tick themselves.
            volunteer.assigned_role_ids = [a.role_id for a in volunteer.assignments.all()]
        if self.layout == "grid":
            ctx["grid_groups"] = grid_groups(ctx["filter_leagues"], ctx["filter_roles"])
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


def grid_groups(leagues, roles) -> list[dict]:
    """Grid column groups: general roles first, then each sub-league and its roles.

    Every sub-league gets a group even without roles, because its first column is the
    "assigned to this sub-league" checkbox.
    """
    roles_by_league: dict[int | None, list] = {}
    for role in roles:
        roles_by_league.setdefault(role.league_id, []).append(role)
    groups = []
    if None in roles_by_league:
        groups.append({"label": "General", "league": None, "roles": roles_by_league[None]})
    for league in leagues:
        groups.append(
            {
                "label": league_label(league),
                "league": league,
                "roles": roles_by_league.get(league.pk, []),
            }
        )
    return groups


def grid_cells(volunteer, groups) -> list[dict]:
    """One cell per grid column, in column order, read off the list view's prefetches."""
    league_rank = {pref.league_id: pref.rank for pref in volunteer.league_preferences.all()}
    wanted_roles = {pref.role_id for pref in volunteer.role_preferences.all()}
    assigned_roles = set(volunteer.assigned_role_ids)
    cells = []
    for group in groups:
        league = group["league"]
        if league is not None:
            cells.append(
                {
                    "kind": "league",
                    "pk": league.pk,
                    "label": league_label(league),
                    "checked": volunteer.assigned_league_id == league.pk,
                    "rank": league_rank.get(league.pk),
                    "group_start": True,
                }
            )
        for index, role in enumerate(group["roles"]):
            cells.append(
                {
                    "kind": "role",
                    "pk": role.pk,
                    "label": str(role),
                    "league_id": role.league_id,
                    "checked": role.pk in assigned_roles,
                    "preferred": role.pk in wanted_roles,
                    "group_start": league is None and index == 0,
                }
            )
    return cells


def assignment_stats(tournament) -> dict:
    """How far the staffing has got: one block per sub-league and its roles.

    Always over the whole tournament, never the filtered page: the point is to see what
    is left to do, and a filter would hide exactly that.
    """
    roles = (
        tournament.volunteer_roles.annotate(volunteer_count=Count("assignments", distinct=True))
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
    return {"stats_groups": groups}


class VolunteerInlineAssignView(HostRequiredMixin, View):
    """Save the per-row league and roles straight from the table or the grid.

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

        # The grid posts its sub-league column as checkboxes; with JS off a host can tick
        # two, and silently keeping one of them would lose the other without a word.
        for volunteer in volunteers:
            if len(request.POST.getlist(f"row_league_{volunteer.pk}")) > 1:
                return self.respond(
                    request, f"Pick one sub-league at most for {volunteer.full_name}.", ok=False
                )

        league_by_pk = {str(league.pk): league for league in self.tournament.leagues.all()}
        role_pks = set(self.tournament.volunteer_roles.values_list("pk", flat=True))
        with transaction.atomic():
            for volunteer in volunteers:
                league = league_by_pk.get(request.POST.get(f"row_league_{volunteer.pk}", ""))
                if volunteer.assigned_league_id != (league.pk if league else None):
                    volunteer.assigned_league = league
                    volunteer.save(update_fields=["assigned_league"])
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
        ctx["experience"] = volunteer.experience.all()
        ctx["league_preferences"] = volunteer.league_preferences.select_related("league")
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
        if data["league_pref_pks"]:
            volunteer.league_preferences.all().delete()
            VolunteerLeaguePreference.objects.bulk_create(
                VolunteerLeaguePreference(volunteer=volunteer, league_id=pk, rank=rank)
                for rank, pk in enumerate(data["league_pref_pks"], start=1)
            )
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


class VolunteerRoleCreateView(_SetupFormMixin, CreateView):
    form_class = VolunteerRoleForm
    model = VolunteerRole
    noun = "volunteer role"
    submit_label = "Create"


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
