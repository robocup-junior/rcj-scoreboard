"""HTML class-based views for League + Stage CRUD (issue #11).

Mirrors the structure of ``core.tournament_views``: mutating views
use ``HostRequiredMixin``, read views use ``PublicOrMemberMixin``.
Each league-specific view composes ``_LeagueScopedMixin`` to resolve
``self.get_league()`` from the ``<abbrev>`` URL kwarg.
"""

import json

from django.db import IntegrityError, transaction
from django.db.models import Max, ProtectedError, RestrictedError
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views import View
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, DeleteView, UpdateView

from core.forms import (
    LeagueCreateForm,
    LeagueUpdateForm,
    StageCreateForm,
    StageUpdateForm,
)
from core.mixins import HostRequiredMixin, PublicOrMemberMixin, _LeagueScopedMixin
from core.models import League, Stage, Tournament
from core.scopes import can_edit_tournament
from core.tournament_views import _nav_items


class _LeagueHasTeams(Exception):
    """Internal control-flow sentinel for LeagueDeleteView.

    Raised from inside the delete atomic() block when the locked
    re-check finds teams on the league. Catching a real exception
    is the clean way to roll the transaction back and surface a
    user-visible error; a plain ``return`` from inside
    ``transaction.atomic()`` would commit the (empty) transaction
    without rolling back the select_for_update advisory lock on
    backends that hold it beyond statement scope.
    """

    def __init__(self, count: int):
        self.count = count
        super().__init__(f"league has {count} teams")


class LeagueListView(PublicOrMemberMixin, ListView):
    """Reorderable list of leagues in a tournament.

    Read-gated: visible to anyone who can see the tournament (public +
    members). Drag-drop reorder chrome and create/edit/delete buttons
    are template-gated on ``can_edit``.
    """

    template_name = "league/list.html"
    context_object_name = "leagues"

    def get_queryset(self):
        return self.tournament.leagues.order_by("order", "name")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx


class LeagueCreateView(HostRequiredMixin, CreateView):
    """Create a new league. Host-only (site/region admins pass via HostRequiredMixin).

    The ``tournament`` FK and ``order`` field are set in form_valid:
    tournament from the URL, order auto-appended as max(existing)+1.
    Race handling mirrors TournamentCreateView — concurrent inserts
    that both pass validate_unique but collide at the DB layer surface
    as a form-level error rather than a 500.
    """

    form_class = LeagueCreateForm
    template_name = "league/form.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = "New league"
        ctx["submit_label"] = "Create"
        return ctx

    def form_valid(self, form):
        form.instance.tournament = self.tournament
        try:
            with transaction.atomic():
                # Lock the tournament row so two concurrent POSTs
                # cannot both read the same Max("order") and collide
                # on core_league_tournament_order_uniq. select_for_update
                # serialises them at the row-level; the second waits
                # until the first commits, then reads the new max.
                Tournament.objects.select_for_update().filter(pk=self.tournament.pk).get()
                current_max = self.tournament.leagues.aggregate(m=Max("order"))["m"] or 0
                form.instance.order = current_max + 1
                self.object = form.save()
        except IntegrityError:
            # With the tournament row locked, order-unique collisions
            # are no longer possible. This remains the catch-all for
            # the abbrev/name UNIQUE constraint races between two
            # concurrent creates (both passing validate_unique).
            form.add_error(
                "abbrev",
                "A league with this name or abbrev already exists. Try a different value.",
            )
            return self.form_invalid(form)
        return redirect(
            "tournament:league_detail",
            slug=self.tournament.slug,
            abbrev=self.object.abbrev,
        )


class LeagueDetailView(PublicOrMemberMixin, _LeagueScopedMixin, TemplateView):
    """League detail = metadata + reorderable stages list.

    Read-gated like LeagueListView. Host-only chrome (edit/delete
    buttons, drag handles, new-stage button) is template-gated on
    ``can_edit``.
    """

    template_name = "league/detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stages"] = self.get_league().stages.order_by("order")
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["nav_items"] = _nav_items(self.tournament)
        return ctx


class LeagueUpdateView(HostRequiredMixin, _LeagueScopedMixin, UpdateView):
    """Edit a league. Host-only. Uses _LeagueScopedMixin to resolve the
    target row; UpdateView's get_object is overridden to defer to
    self.get_league() so a single code path resolves the league.
    """

    form_class = LeagueUpdateForm
    template_name = "league/form.html"

    def get_object(self, queryset=None):
        return self.get_league()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"Edit {self.object.abbrev}"
        ctx["submit_label"] = "Save"
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:league_detail",
            kwargs={"slug": self.tournament.slug, "abbrev": self.object.abbrev},
        )

    def form_valid(self, form):
        # Mirror of LeagueCreateView race handling: validate_unique catches
        # the common case, but concurrent renames can race at the DB layer.
        try:
            with transaction.atomic():
                return super().form_valid(form)
        except IntegrityError:
            form.add_error(
                "abbrev",
                "A league with this name or abbrev already exists. Try a different value.",
            )
            return self.form_invalid(form)


class LeagueDeleteView(HostRequiredMixin, _LeagueScopedMixin, DeleteView):
    """Delete a league. Host-only. Typed-abbrev confirmation.

    Four safeguards on top of the baseline DeleteView:

    1. HTTP DELETE is stripped from http_method_names for the same
       reason TournamentDeleteView does so: Django's DeletionMixin
       wires .delete() to dispatch independently of .post(), so an
       authenticated host with a CSRF token could bypass the typed
       confirmation. We only want browser GET+POST.

    2. Typed-abbrev re-entry gate (mismatch -> re-render).

    3. AC #5 pre-check: refuse if ``teams.exists()``. To close the
       TOCTOU window between the pre-check and the actual delete,
       the whole post path runs inside ``transaction.atomic()`` with
       the league row locked via ``select_for_update``. On
       PostgreSQL this also blocks concurrent INSERTs on
       ``Team.league`` that reference the locked row, so a team
       cannot sneak in after the pre-check and be cascade-deleted
       silently. SQLite's row-level lock semantics are weaker but
       the serialisation still matches at the wall-clock boundary.

    4. ProtectedError catch: the cascade collector surfaces PROTECT
       violations from ``StageEntry.team`` (a team that is in a
       frozen entry cannot be cascade-deleted). This path is
       reachable today via a league with teams that already have
       entries; not a future-only concern.
    """

    http_method_names = ["get", "post", "head", "options"]
    template_name = "league/delete.html"

    def get_object(self, queryset=None):
        return self.get_league()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.object
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx.setdefault("confirm_error", None)
        return ctx

    def post(self, request, *args, **kwargs):
        # Hold the confirm-abbrev check outside the transaction: it does
        # not touch the DB and a mismatch should re-render without opening
        # a write connection.
        self.object = self.get_object()
        confirm = request.POST.get("confirm_abbrev", "").strip().upper()
        if confirm != self.object.abbrev:
            ctx = self.get_context_data(object=self.object)
            ctx["confirm_error"] = (
                f"Type the league abbrev '{self.object.abbrev}' exactly to confirm."
            )
            return self.render_to_response(ctx)

        try:
            with transaction.atomic():
                # Lock the target row so a concurrent team-insert
                # referencing this league serialises against us. The
                # re-fetch is required because select_for_update cannot
                # run on an already-loaded instance.
                locked = League.objects.select_for_update().filter(pk=self.object.pk).get()
                self.object = locked
                if locked.teams.exists():
                    # Not an exception we raise from inside the atomic
                    # block; roll back implicitly by returning the
                    # rendered response below (atomic exits cleanly).
                    raise _LeagueHasTeams(locked.teams.count())
                return super().post(request, *args, **kwargs)
        except _LeagueHasTeams as e:
            ctx = self.get_context_data(object=self.object)
            ctx["confirm_error"] = (
                f"This league has {e.count} team(s). Remove "
                "teams first, or withdraw them, before deleting the "
                "league."
            )
            return self.render_to_response(ctx)
        except ProtectedError:
            ctx = self.get_context_data(object=self.object)
            ctx["confirm_error"] = (
                "This league cannot be deleted because one or more of "
                "its teams are recorded in frozen stage entries. "
                "Resolve those first."
            )
            return self.render_to_response(ctx)

    def get_success_url(self):
        return reverse(
            "tournament:league_list",
            kwargs={"slug": self.tournament.slug},
        )


def _reindex_order_inner(queryset, ordered_ids):
    """Two-pass reindex assuming ordered_ids is validated to match the
    queryset's pk set exactly.

    Pass 1 assigns each row a temporary ``order`` value that is
    guaranteed to be:

    * unique across the set (bijective with rank), and
    * strictly greater than every ``order`` currently persisted for the
      queryset,

    so the per-parent ``UniqueConstraint(order)`` can never fire
    mid-update. The temporary base is computed inside this helper from
    the queryset's current Max("order") plus the number of rows being
    reindexed, then each pk gets ``base + rank``. This is safe against
    legacy data with arbitrarily large ``order`` values (no hard-coded
    million-offset assumption) and against pk ranges that exceed 1e6.

    Pass 2 assigns the final 1..N ranks in submitted sequence.

    The caller MUST wrap in ``transaction.atomic()`` and hold a
    ``select_for_update()`` on the parent row; this helper does not
    take the lock itself, because it runs inside endpoints that have
    already validated the ordered_ids against the locked queryset.
    """
    current_max = queryset.aggregate(m=Max("order"))["m"] or 0
    temp_base = current_max + len(ordered_ids) + 1
    for rank, pk in enumerate(ordered_ids, start=1):
        queryset.filter(pk=pk).update(order=temp_base + rank)
    for rank, pk in enumerate(ordered_ids, start=1):
        queryset.filter(pk=pk).update(order=rank)


class LeagueReorderView(HostRequiredMixin, View):
    """POST JSON {"ordered_ids": [pk, ...]} to reorder leagues.

    Response: 204 on success; 400 with {"error": "...", "detail": ...}
    on validation failure.

    The id-set validation AND the two-pass reindex both run inside
    the same ``transaction.atomic()`` block with a
    ``select_for_update()`` on the parent ``Tournament`` row. This
    prevents two races that otherwise slip through:

    1. Stale membership: a concurrent league create/delete between
       the id-set check and the reindex would leave the submitted
       set inconsistent with the DB; validating inside the locked
       scope means the check reflects the same snapshot the reindex
       operates on.
    2. Interleaved reorders: two concurrent drag-drop saves would
       otherwise see the same pre-state and last-writer-wins on the
       final order. The lock serialises them.
    """

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        try:
            body = json.loads(request.body.decode("utf-8"))
        except json.JSONDecodeError, UnicodeDecodeError:
            return JsonResponse({"error": "invalid_json"}, status=400)

        ordered_ids = body.get("ordered_ids")
        if not isinstance(ordered_ids, list) or not all(isinstance(x, int) for x in ordered_ids):
            return JsonResponse({"error": "malformed_body"}, status=400)

        with transaction.atomic():
            Tournament.objects.select_for_update().filter(pk=self.tournament.pk).get()
            queryset = self.tournament.leagues.all()
            current_ids = set(queryset.values_list("pk", flat=True))
            submitted_ids = set(ordered_ids)
            missing = sorted(current_ids - submitted_ids)
            extra = sorted(submitted_ids - current_ids)
            if missing or extra:
                # Returning from inside atomic() rolls back the empty
                # transaction cleanly; no writes have happened yet.
                return JsonResponse(
                    {
                        "error": "id_set_mismatch",
                        "detail": {"missing": missing, "extra": extra},
                    },
                    status=400,
                )
            _reindex_order_inner(queryset, ordered_ids)

        return HttpResponse(status=204)


class StageCreateView(HostRequiredMixin, _LeagueScopedMixin, CreateView):
    """Create a new stage within a league. Host-only.

    ``league_app`` is hardcoded to the string ``"soccer"`` — v1
    supports exactly one league app; #38 replaces this literal with
    a registry lookup. ``order`` is set to max(existing)+1.
    ``status`` stays at the model default.
    """

    form_class = StageCreateForm
    template_name = "stage/form.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"New stage in {self.get_league().abbrev}"
        ctx["submit_label"] = "Create"
        return ctx

    def form_valid(self, form):
        league = self.get_league()
        form.instance.league = league
        form.instance.league_app = "soccer"
        with transaction.atomic():
            # Lock the league row to serialise concurrent stage
            # creates. Without this lock, two POSTs can compute the
            # same Max("order") and the second collides on
            # core_stage_league_order_uniq. Mirrors LeagueCreateView's
            # tournament-row lock pattern.
            League.objects.select_for_update().filter(pk=league.pk).get()
            current_max = league.stages.aggregate(m=Max("order"))["m"] or 0
            form.instance.order = current_max + 1
            self.object = form.save()
        return redirect(
            "tournament:league_detail",
            slug=self.tournament.slug,
            abbrev=league.abbrev,
        )


class StageUpdateView(HostRequiredMixin, _LeagueScopedMixin, UpdateView):
    """Edit a stage. Host-only. URL carries both <abbrev> and <pk>;
    the view enforces that the stage belongs to the league so URL
    tampering ("edit pk=42 under league=IR even though pk=42 is in
    league=VIS") 404s instead of quietly editing the wrong row.
    """

    form_class = StageUpdateForm
    template_name = "stage/form.html"
    pk_url_kwarg = "pk"

    def get_queryset(self):
        return self.get_league().stages.all()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx["form_title"] = f"Edit stage: {self.object.name}"
        ctx["submit_label"] = "Save"
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:league_detail",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
            },
        )


class StageDeleteView(HostRequiredMixin, _LeagueScopedMixin, DeleteView):
    """Delete a stage. Host-only. Single-button confirmation.

    Two pre-checks protect tournament history:

    1. ``stage.entries.exists()`` — StageEntry.stage is CASCADE, so
       deleting a stage silently drops participation records that are
       the SSOT for standings and fixtures (see StageEntry docstring).
       A draft stage without entries is safe to delete; anything else
       is refused.
    2. ``stage.status != DRAFT`` — once fixture generation (#20) flips
       a stage to open/complete, deleting it would erase results too.
       Forbid delete outside draft state regardless of entry count.

    ``RestrictedError`` is raised by Django when ``RESTRICT`` FKs block
    a cascade; the current path is ``SoccerStageConfig.seed_source_stage``
    (soccer/models.py), which prevents deleting a stage whose standings
    seed another stage. Catch it and re-render with a user-visible
    error instead of a 500.
    """

    template_name = "stage/delete.html"
    pk_url_kwarg = "pk"

    def get_queryset(self):
        return self.get_league().stages.all()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = self.object
        ctx["nav_items"] = _nav_items(self.tournament)
        ctx.setdefault("delete_error", None)
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:league_detail",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
            },
        )

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        if self.object.status != Stage.Status.DRAFT:
            ctx = self.get_context_data(object=self.object)
            ctx["delete_error"] = (
                f"This stage is {self.object.get_status_display().lower()}, "
                "not draft. Stages that have been opened or completed "
                "cannot be deleted; archive the tournament instead."
            )
            return self.render_to_response(ctx)
        if self.object.entries.exists():
            ctx = self.get_context_data(object=self.object)
            entry_count = self.object.entries.count()
            ctx["delete_error"] = (
                f"This stage has {entry_count} entered team(s). "
                "Remove entries first before deleting the stage."
            )
            return self.render_to_response(ctx)
        try:
            return super().post(request, *args, **kwargs)
        except RestrictedError:
            ctx = self.get_context_data(object=self.object)
            ctx["delete_error"] = (
                "This stage cannot be deleted because another stage's "
                "seed source points at it. Reassign or delete the "
                "dependent stage first."
            )
            return self.render_to_response(ctx)


class StageReorderView(HostRequiredMixin, _LeagueScopedMixin, View):
    """POST JSON {"ordered_ids": [pk, ...]} to reorder stages within
    a league. Same shape and race-safety contract as LeagueReorderView;
    scope differs (locks ``League`` row, operates on ``league.stages``).
    """

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        try:
            body = json.loads(request.body.decode("utf-8"))
        except json.JSONDecodeError, UnicodeDecodeError:
            return JsonResponse({"error": "invalid_json"}, status=400)

        ordered_ids = body.get("ordered_ids")
        if not isinstance(ordered_ids, list) or not all(isinstance(x, int) for x in ordered_ids):
            return JsonResponse({"error": "malformed_body"}, status=400)

        league = self.get_league()
        with transaction.atomic():
            League.objects.select_for_update().filter(pk=league.pk).get()
            queryset = league.stages.all()
            current_ids = set(queryset.values_list("pk", flat=True))
            submitted_ids = set(ordered_ids)
            missing = sorted(current_ids - submitted_ids)
            extra = sorted(submitted_ids - current_ids)
            if missing or extra:
                return JsonResponse(
                    {
                        "error": "id_set_mismatch",
                        "detail": {"missing": missing, "extra": extra},
                    },
                    status=400,
                )
            _reindex_order_inner(queryset, ordered_ids)

        return HttpResponse(status=204)
