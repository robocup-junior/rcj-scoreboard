"""Volunteer manager views. Host-only throughout: these rows hold personal data."""

import logging
import secrets
import uuid
from collections import Counter
from functools import cached_property

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, IntegerField, Q, Value, When
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils.http import content_disposition_header
from django.views import View
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, FormView, UpdateView

from core.archive import lock_tournament
from core.audit import import_context
from core.crud import ConfirmDeleteView, FormPageMixin
from core.csv_import import MAX_ROWS
from core.csv_import_volunteer import (
    CSV_TEMPLATE_HEADER,
    csv_template,
    needs_staff_confirmation,
    new_role_specs,
    parse_volunteers_csv,
    spec_key,
)
from core.default_roles import default_keys_given_by
from core.forms.team import CsvUploadForm
from core.forms.volunteer import (
    VolunteerEventForm,
    VolunteerForm,
    VolunteerRoleCreateForm,
    VolunteerRoleForm,
)
from core.mixins import CapabilityRequiredMixin
from core.models import League, Person, Role, VolunteerEvent
from core.models_people import in_discipline
from core.nav import NextUrlMixin, safe_next_url
from core.people import (
    assign_roles,
    assigned_tokens,
    grant_staff_defaults,
    grantable_keys,
    group_options,
    holding,
    may_edit_roles,
    merge_into_builtin,
    notify_grant,
    role_options,
    without_roles,
)
from core.roles import ROLES, Cap
from core.views.team_import import failure_reason

logger = logging.getLogger(__name__)

DUPLICATE_REASON = "a duplicate email or another constraint collision"


class _VolunteerManagerMixin(CapabilityRequiredMixin):
    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE


def _session_key_for(tournament) -> str:
    return f"volunteer_import:{tournament.pk}"


def _notify(request, granted) -> None:
    """Mail each ``(volunteer, newly granted staff keys and referee role labels)`` pair once:
    their account, or their e-mail before they have one."""
    for volunteer, keys in granted:
        recipient = volunteer.user if volunteer.user_id is not None else volunteer
        if keys and recipient.email:
            labels = [ROLES[key].label if key in ROLES else key for key in keys]
            notify_grant(request, recipient, volunteer.tournament, labels)


class _VolunteerScopedMixin(_VolunteerManagerMixin):
    @cached_property
    def volunteer(self) -> Person:
        # Scoped to the URL tournament so a foreign volunteer pk 404s.
        return get_object_or_404(self.tournament.people, pk=self.kwargs["pk"])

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
        if filters["league_types"]:
            wanted = Q(pk__in=[])
            for kind in filters["league_types"]:
                if kind == "none":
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
        tokens = assigned_tokens(ctx["volunteers"])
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
    volunteers = tournament.people.filter(status=Person.Status.APPROVED).only("pk", "user_id")
    leagues = tournament.leagues.all()
    options = sport_options(tournament, sport)
    if sport:
        volunteers = in_discipline(volunteers, sport)
        leagues = leagues.filter(league_type=sport)
    held = assigned_tokens(volunteers)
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
        rows = self.tournament.people.filter(pk__in=row_pks, status=Person.Status.APPROVED)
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

        held = assigned_tokens(volunteers)
        granted = []
        try:
            with transaction.atomic():
                granted = [self.save_row(v, types[v.pk], held[v.pk]) for v in volunteers]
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

    def save_row(self, volunteer, league_type: str, held: set[str]) -> tuple:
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
        keys = assign_roles(volunteer, wanted, by=self.request.user, shown=shown)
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

    def check_deletable(self) -> str | None:
        """A person whose referee add-on is on matches stays: the matches name them."""
        from soccer.models import Match

        matches = Match.objects.filter(match_referees__referee__person=self.object).order_by("pk")
        if not matches:
            return None
        names = ", ".join(str(match) for match in matches)
        return (
            f"{self.object.full_name} is the referee of {names}. Remove them from those "
            "matches first, then delete."
        )

    def form_valid(self, form):
        # Their referee add-on has no matches (``check_deletable``): it goes first, as the
        # person may not be deleted while it exists.
        from soccer.models import Referee

        Referee.objects.filter(person=self.object).delete()
        return super().form_valid(form)

    def get_confirm_warning(self):
        return (
            "Their preferences, assignments and ticked experience go with them. Staff "
            "roles stay with their sign-in account: remove those under Volunteer Accounts."
        )


class VolunteerImportTemplateView(_VolunteerManagerMixin, View):
    """The exact file the upload page expects, with one filled-in example row."""

    http_method_names = ["get", "head", "options"]

    def get(self, request, *args, **kwargs):
        response = HttpResponse(csv_template(self.tournament), content_type="text/csv")
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename="volunteers-template.csv"
        )
        return response


class VolunteerImportUploadView(FormPageMixin, _VolunteerManagerMixin, FormView):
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
            "volunteer/import_preview.html",
            _preview_context(
                self,
                parsed.rows,
                parsed.summary,
                has_errors=has_errors,
                preview_id=preview_id,
                default_roles=[ROLES[key] for key in default_keys],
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


class VolunteerImportConfirmView(_VolunteerManagerMixin, View):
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

        _notify(request, self.granted)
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

    def ask_to_confirm(self, stash, summary, confirm_error=None, *, default_keys=None):
        """The preview again, with the staff box; the stash stays so a ticked retry works."""
        return render(
            self.request,
            "volunteer/import_preview.html",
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

    def ensure_roles(self, rows) -> dict[tuple, int]:
        """Custom roles named in the file but missing here are created, not rejected.

        ``get_or_create`` because two previews can race on the same new role name; never a
        role carrying a permission set (the parser resolves those names to built-in roles).
        """
        pks = {}
        sports = dict(self.tournament.leagues.values_list("pk", "league_type"))
        for spec in new_role_specs(row["data"] for row in rows):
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
        return redirect(self.url("tournament:volunteer_import"))


class VolunteerSetupView(_VolunteerManagerMixin, TemplateView):
    """The host-configurable vocabulary every volunteer form and import resolves against."""

    template_name = "volunteer/setup.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        # Leagues come from the tournament itself; this page only owns roles and events.
        ctx["leagues"] = self.tournament.leagues.all()
        ctx["builtin_roles"] = list(ROLES.values())
        # Roles carrying a permission are the built-in roles above, not custom ones.
        ctx["volunteer_roles"] = self.tournament.roles.filter(permission="").select_related(
            "league"
        )
        ctx["volunteer_events"] = self.tournament.volunteer_events.all()
        return ctx


class _SetupObjectMixin(_VolunteerManagerMixin):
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
        return self.url("tournament:volunteer_setup")


class _SetupFormMixin(FormPageMixin, _SetupObjectMixin):
    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tournament": self.tournament}

    def get_form_title(self):
        return f"Edit {self.noun}: {self.object}" if self.object else f"New {self.noun}"


class _SetupDeleteMixin(_SetupObjectMixin):
    def get_confirm_heading(self):
        return f"Delete {self.noun} {self.object}?"


class _RoleEditGate:
    """The role pages: organizers only (``core.people.may_edit_roles``)."""

    def has_required_role(self, user, tournament) -> bool:
        return super().has_required_role(user, tournament) and may_edit_roles(user, tournament)


class VolunteerRoleCreateView(_RoleEditGate, _SetupFormMixin, FormView):
    """A custom role: one name ticked across several leagues becomes one role per league."""

    form_class = VolunteerRoleCreateForm
    submit_label = "Create"

    def get_form_title(self):
        return "New volunteer role"

    def form_valid(self, form):
        roles = form.save()
        messages.success(self.request, f"Created {', '.join(role.label for role in roles)}.")
        return redirect(self.get_success_url())


class VolunteerRoleUpdateView(_RoleEditGate, _SetupFormMixin, UpdateView):
    """A role without a permission; the referee role only gets a new name or position."""

    form_class = VolunteerRoleForm
    model = Role
    lookup = {"permission": ""}
    noun = "volunteer role"

    def form_valid(self, form):
        key = form.cleaned_data.get("merge_into")
        if not key:
            return super().form_valid(form)
        if self.request.POST.get("confirm_replace") != "1":
            return self.render_to_response(
                self.get_context_data(form=form, replace_confirm=self.merge_confirm(key))
            )
        # The stored role, not the form's edited copy: nothing else is saved on a replace.
        role = Role.objects.select_related("league").get(pk=self.object.pk)
        label = role.label
        try:
            with transaction.atomic():
                granted = merge_into_builtin(role, key, by=self.request.user)
        except ValidationError as exc:
            form.add_error("merge_into", exc)
            return self.form_invalid(form)
        _notify(self.request, granted)
        messages.success(
            self.request,
            f"{label} replaced by {ROLES[key].label}; "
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
        built_in = ROLES[key].label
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


class VolunteerRoleDeleteView(_RoleEditGate, _SetupDeleteMixin, ConfirmDeleteView):
    """Custom roles only: the built-in roles (with a permission, or the referee role) stay."""

    model = Role
    lookup = {"permission": "", "is_referee": False}
    noun = "volunteer role"

    def get_confirm_warning(self):
        return f"This also deletes {self.object.assignments.count()} assignment(s) of this role."


class VolunteerEventCreateView(_SetupFormMixin, CreateView):
    form_class = VolunteerEventForm
    model = VolunteerEvent
    noun = "past tournament"
    submit_label = "Create"


class VolunteerEventUpdateView(_SetupFormMixin, UpdateView):
    form_class = VolunteerEventForm
    model = VolunteerEvent
    noun = "past tournament"


class VolunteerEventDeleteView(_SetupDeleteMixin, ConfirmDeleteView):
    model = VolunteerEvent
    noun = "past tournament"

    def get_confirm_warning(self):
        return f"{self.object.volunteers.count()} volunteer(s) have this past tournament ticked."
