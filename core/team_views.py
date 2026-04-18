"""HTML class-based views for Team CRUD and CSV import (issue #12).

Read views use ``PublicOrMemberMixin`` so editors and anonymous viewers
of public tournaments can see the roster. All mutating views use
``HostRequiredMixin`` — per Phase 1 policy (see memory:
feedback_editor_role_phase1.md), editors are scorekeeper-only and
cannot CRUD teams. Every view composes ``_LeagueScopedMixin`` to
resolve ``self.get_league()`` from the ``<abbrev>`` URL kwarg.
"""

from datetime import UTC, datetime

from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views import View
from django.views.generic import ListView
from django.views.generic.edit import CreateView, DeleteView, FormView, UpdateView

from core.csv_import import parse_teams_csv
from core.forms import TeamForm, TeamImportUploadForm
from core.mixins import HostRequiredMixin, PublicOrMemberMixin, _LeagueScopedMixin
from core.scopes import can_edit_tournament, can_enter_results
from core.tournament_views import _nav_items


class TeamListView(PublicOrMemberMixin, _LeagueScopedMixin, ListView):
    """Roster for one league.

    Visible to anyone who can see the tournament (public for public
    tournaments, members for private). Host-only chrome (New / Import /
    Edit / Delete buttons) is template-gated on ``can_edit``. Mentor /
    members columns are template-gated on ``can_see_member_fields`` so
    anonymous viewers of a public tournament do not see PII about
    minors.
    """

    template_name = "team/list.html"
    context_object_name = "teams"

    def get_queryset(self):
        return self.get_league().teams.all()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["can_see_member_fields"] = self.request.user.is_authenticated and can_enter_results(
            self.request.user, self.tournament
        )
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx


class TeamCreateView(HostRequiredMixin, _LeagueScopedMixin, CreateView):
    """Create a new team in the current league. Host-only.

    ``league`` is set in ``form_valid``; the form does not expose it
    so devtools cannot rewrite the hidden field. The race-safety
    `IntegrityError` catch mirrors LeagueCreateView: `validate_unique`
    catches the common collision, but two concurrent inserts can
    both pass validation and collide at the DB layer on
    `(league, name)` or `(league, start_number)` — surface as a
    form-level error rather than a 500.
    """

    form_class = TeamForm
    template_name = "team/form.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"New team in {self.get_league().abbrev}"
        ctx["submit_label"] = "Create"
        return ctx

    def form_valid(self, form):
        form.instance.league = self.get_league()
        try:
            with transaction.atomic():
                self.object = form.save()
        except IntegrityError:
            form.add_error(
                None,
                "A team with this name or start_number already exists in "
                "this league. Try a different value.",
            )
            return self.form_invalid(form)
        return redirect(
            "tournament:team_list",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
        )


class TeamUpdateView(HostRequiredMixin, _LeagueScopedMixin, UpdateView):
    """Edit a team. Host-only.

    URL tampering ("edit pk=42 under league=IR even though pk=42 is
    in league=VIS") 404s instead of editing the wrong team — the
    queryset scopes to self.get_league().teams so a cross-league pk
    simply does not match.
    """

    form_class = TeamForm
    template_name = "team/form.html"
    pk_url_kwarg = "pk"

    def get_queryset(self):
        return self.get_league().teams.all()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"Edit team: {self.object.name}"
        ctx["submit_label"] = "Save"
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:team_list",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
            },
        )

    def form_valid(self, form):
        try:
            with transaction.atomic():
                return super().form_valid(form)
        except IntegrityError:
            form.add_error(
                None,
                "A team with this name or start_number already exists in "
                "this league. Try a different value.",
            )
            return self.form_invalid(form)


class TeamDeleteView(HostRequiredMixin, _LeagueScopedMixin, DeleteView):
    """Delete a team. Host-only.

    PROTECT via StageEntry.team (and Match.* when #16 lands) blocks
    the DB-level cascade once the team is in play, so we do not need
    a typed-name confirmation gate — a misclick before any stage
    entry exists is recoverable (re-create via form or re-import).

    HTTP DELETE is stripped from http_method_names for consistency
    with League/Stage delete: Django's DeletionMixin.delete() is
    wired to dispatch independently of post(), so keeping DELETE
    available would bypass the confirmation page with a raw HTTP
    DELETE + CSRF token.
    """

    http_method_names = ["get", "post", "head", "options"]
    template_name = "team/delete.html"
    pk_url_kwarg = "pk"
    context_object_name = "team"

    def get_queryset(self):
        return self.get_league().teams.all()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["stage_entry_count"] = self.object.stage_entries.count()
        # Match-count cannot be computed until #16 adds the Match model
        # with a FK to Team. Until then, zero is the accurate placeholder.
        ctx["match_count"] = 0
        ctx.setdefault("delete_error", None)
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:team_list",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
            },
        )

    def post(self, request, *args, **kwargs):
        try:
            return super().post(request, *args, **kwargs)
        except ProtectedError:
            self.object = self.get_object()
            ctx = self.get_context_data(object=self.object)
            ctx["delete_error"] = (
                "This team cannot be deleted because it is entered "
                "in one or more stages. Withdraw its stage entries "
                "first, or delete the stage."
            )
            return self.render_to_response(ctx)


TEAM_IMPORT_SESSION_KEY = "team_import:{league_pk}"


def _session_key_for(league):
    return TEAM_IMPORT_SESSION_KEY.format(league_pk=league.pk)


class TeamImportUploadView(HostRequiredMixin, _LeagueScopedMixin, FormView):
    """Upload a CSV and render the preview. Host-only.

    POST parses the file with core.csv_import.parse_teams_csv.
    On whole-file errors -> re-render upload form; no stash.
    On row errors (but clean file) -> render preview with errors, no
    Confirm button, no stash (host must re-upload a fixed file).
    On fully valid import -> stash parsed payload in session under
    the per-league key and render preview with Confirm button.
    """

    form_class = TeamImportUploadForm
    template_name = "team/import_upload.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx

    def form_invalid(self, form):
        # Form-level error (size cap, missing file) - re-render upload page.
        return self.render_to_response(self.get_context_data(form=form))

    def form_valid(self, form):
        uploaded = form.cleaned_data["csv_file"]
        parsed = parse_teams_csv(uploaded, self.get_league())

        if parsed.file_errors:
            # Re-render upload form with whole-file errors; no stash.
            return self.render_to_response(
                {
                    **self.get_context_data(form=form),
                    "file_errors": parsed.file_errors,
                }
            )

        has_errors = any(r.action == "error" for r in parsed.rows)
        if not has_errors:
            # Stash the payload for the confirm view.
            self.request.session[_session_key_for(self.get_league())] = {
                "league_pk": self.get_league().pk,
                "uploaded_at": datetime.now(UTC).isoformat(),
                "rows": [
                    {
                        "row_number": r.row_number,
                        "action": r.action,
                        "data": r.data,
                        "existing_pk": r.existing_pk,
                    }
                    for r in parsed.rows
                    if r.action in ("create", "update")
                ],
                "summary": parsed.summary,
            }

        # Preview renders from a different template than the upload page.
        # Use the generic render shortcut explicitly rather than
        # render_to_response (which would pick template_name).
        return render(
            self.request,
            "team/import_preview.html",
            {
                "tournament": self.tournament,
                "league": self.get_league(),
                "nav_items": _nav_items(self.tournament),
                "rows": parsed.rows,
                "summary": parsed.summary,
                "has_errors": has_errors,
            },
        )


class TeamImportConfirmView(HostRequiredMixin, _LeagueScopedMixin, View):
    """Stub - full implementation lands in Task 12."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        # Task 12 replaces this body with the actual commit flow.
        return HttpResponse(status=501)
