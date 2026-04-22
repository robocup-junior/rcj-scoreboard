"""HTML class-based views for tournament CRUD (issue #10).

Exposes four tournament-scoped views plus a minimal root landing:

- ``HomeView`` (``/``) — lightweight landing so LOGIN_REDIRECT_URL,
  the navbar brand, and TournamentDeleteView's success redirect do
  not hit a 404. Lists tournaments the caller can see.
- ``TournamentDashboardView`` (``/t/<slug>/``) — shared host/public
  landing, gated by ``PublicOrMemberMixin``.
- ``TournamentCreateView`` (``/tournaments/new/``) — region-admin entry
  point; auto-creates a host membership for the caller inside a single
  transaction.
- ``TournamentUpdateView`` (``/t/<slug>/edit/``) — host-only form.
- ``TournamentDeleteView`` (``/t/<slug>/delete/``) — POST-only with
  typed-slug confirmation, ProtectedError guard, and HTTP ``DELETE``
  method rejection so the safeguards cannot be bypassed.

The shared left-nav items live in ``NavItem`` + ``_BASE_NAV_ITEMS``.
"""

from typing import NamedTuple

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import TemplateView, View
from django.views.generic.edit import DeleteView, FormView, UpdateView

from core.forms import TournamentCreateForm, TournamentUpdateForm
from core.mixins import EditorRequiredMixin, HostRequiredMixin, PublicOrMemberMixin
from core.models import RegionAdmin, Tournament, TournamentMembership
from core.scopes import can_edit_tournament, can_enter_results
from soccer.models import Match


class NavItem(NamedTuple):
    """One entry in the tournament-scope left-nav.

    ``tracking_issue`` is the GitHub issue that will flip ``enabled``
    to True and populate ``url_name``; we keep it as data (not as a
    comment next to the tuple) so renames in the issue tracker don't
    rot and so the template can surface it as a hover tooltip later
    without re-plumbing the helper.
    """

    label: str
    url_name: str | None
    enabled: bool
    tracking_issue: int | None = None


# Pre-built nav entries. The `tournament` argument to ``_nav_items`` is
# currently unused — carried forward so future items can gate on
# tournament state (e.g. hide Standings until a Stage is complete) with
# one helper signature change, not a per-caller rewrite.
_BASE_NAV_ITEMS: tuple[NavItem, ...] = (
    NavItem("Dashboard", "tournament:dashboard", True),
    NavItem("Leagues", "tournament:league_list", True),
    NavItem("Referees", None, False, tracking_issue=17),
    NavItem("Schedule", None, False, tracking_issue=26),
    NavItem("Matches", None, False, tracking_issue=27),
    NavItem("Standings", None, False, tracking_issue=30),
    NavItem("Publish", None, False, tracking_issue=30),
)


def _nav_items(tournament):
    """Left-nav entries for the tournament frame.

    Returns the shared nav list for the given tournament. Today the
    argument is unused; downstream issues may narrow or reorder items
    based on tournament state without changing this helper's signature.
    """
    del tournament  # reserved for future per-tournament gating
    return _BASE_NAV_ITEMS


class HomeView(TemplateView):
    """Minimal root landing at ``/``.

    Exists primarily so that LOGIN_REDIRECT_URL (``/``), the navbar
    brand (``/``), the create form's Cancel link (``/``), and
    TournamentDeleteView's success redirect (``/``) all land on a real
    page. A proper "my tournaments" list design is deferred to a
    follow-up; this view is intentionally lean — it lists what the
    caller can see via core.scopes.tournaments_visible_to, offers
    the create button to region admins / site admins, and prompts
    anonymous visitors to sign in.
    """

    template_name = "home.html"

    def get_context_data(self, **kwargs):
        from core.scopes import tournaments_visible_to

        ctx = super().get_context_data(**kwargs)
        ctx["visible_tournaments"] = tournaments_visible_to(self.request.user).order_by(
            "-start_date"
        )[:20]
        user = self.request.user
        ctx["can_create_tournament"] = bool(
            user.is_authenticated
            and (user.is_superuser or RegionAdmin.objects.filter(user=user).exists())
        )
        return ctx


class TournamentDashboardView(PublicOrMemberMixin, TemplateView):
    """Tournament landing page at /t/<slug>/.

    Visible per PublicOrMemberMixin semantics (#9): private tournaments
    404 for non-members. Host-only action buttons are conditionally
    rendered in the template via ``can_edit``.
    """

    template_name = "tournament/dashboard.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["leagues"] = self.tournament.leagues.order_by("order", "name")
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        ctx["nav_items"] = _nav_items(self.tournament)
        if can_enter_results(self.request.user, self.tournament):
            ctx["recent_scheduled_matches"] = list(
                Match.objects.filter(
                    stage__league__tournament=self.tournament,
                    status=Match.Status.SCHEDULED,
                )
                .select_related("home_team", "away_team", "stage__league")
                .order_by("scheduled_start", "stage__order", "sequence")[:10]
            )
            ctx["results_entry_enabled"] = True
        else:
            ctx["results_entry_enabled"] = False
        return ctx


class TournamentCreateView(LoginRequiredMixin, FormView):
    """Create a new tournament; caller becomes host (non-superusers).

    Site admins pass through without needing a RegionAdmin row, and
    intentionally do NOT get a host membership — their `is_superuser`
    already grants every tournament-scope right; a redundant row would
    only add noise to the audit trail.
    """

    template_name = "tournament/create.html"
    form_class = TournamentCreateForm

    def dispatch(self, request, *args, **kwargs):
        # Non-superuser must be a region admin somewhere to see the form
        # at all. LoginRequiredMixin handles the anonymous redirect
        # before this branch via super().dispatch below.
        if (
            request.user.is_authenticated
            and not request.user.is_superuser
            and not RegionAdmin.objects.filter(user=request.user).exists()
        ):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def form_valid(self, form):
        # ModelForm.validate_unique catches the common duplicate-slug case
        # before we ever reach here. But two concurrent creates can BOTH
        # pass validation (neither sees the other's row yet) and then
        # race to the UNIQUE constraint — the loser gets IntegrityError.
        # Convert that into a form-level error and re-render instead of
        # leaking a 500 to the user. The atomic block keeps the
        # Tournament + TournamentMembership writes all-or-nothing.
        #
        # The catch is deliberately broad (any IntegrityError) rather
        # than parsed by message: non-slug IntegrityErrors in this view
        # would only arise from concurrent deletion of one of the FK
        # targets in the same window — the selected Region
        # (RegionAdmin.region is PROTECT-guarded so this is unreachable
        # for region admins; only a site-admin + site-admin race),
        # or the acting User for the TournamentMembership insert.
        # Both are vanishingly rare in practice. Mislabeling them as
        # "slug just created" confuses in the worst case; it does not
        # corrupt data.
        try:
            with transaction.atomic():
                tournament = form.save()
                if not self.request.user.is_superuser:
                    TournamentMembership.objects.create(
                        user=self.request.user,
                        tournament=tournament,
                        role=TournamentMembership.Role.HOST,
                    )
        except IntegrityError:
            form.add_error(
                "slug",
                "A tournament with this slug was just created. Try a different slug.",
            )
            return self.form_invalid(form)
        return redirect("tournament:dashboard", slug=tournament.slug)


class TournamentUpdateView(HostRequiredMixin, UpdateView):
    """Edit tournament config. Host-only (site/region admins pass via HostRequiredMixin).

    The region FK is not editable — cross-region transfers are a
    site-admin operation via Django admin (v1 scope cut).
    """

    model = Tournament
    form_class = TournamentUpdateForm
    template_name = "tournament/edit.html"
    slug_field = "slug"
    slug_url_kwarg = "slug"

    def get_success_url(self):
        return reverse("tournament:dashboard", kwargs={"slug": self.object.slug})

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.object
        ctx["nav_items"] = _nav_items(self.object)
        return ctx

    def form_valid(self, form):
        # Mirror of TournamentCreateView.form_valid: ModelForm's
        # validate_unique catches the common duplicate-slug case, but
        # two concurrent slug-renames can both pass validation and race
        # to the DB UNIQUE constraint. Catch the loser's IntegrityError
        # and convert to a slug-field form error instead of a 500.
        try:
            return super().form_valid(form)
        except IntegrityError:
            form.add_error(
                "slug",
                "A tournament with this slug already exists. Try a different slug.",
            )
            return self.form_invalid(form)


class TournamentDeleteView(HostRequiredMixin, DeleteView):
    """Delete a tournament. Host-only; audit-logged via django-auditlog.

    Two hazard mitigations on top of the baseline DeleteView:

    1. The cascade from Tournament reaches Team via League, and Team is
       PROTECT-referenced by StageEntry (core.models §StageEntry: "use
       status=withdrawn to remove a team from play without touching
       matches that have already been scheduled"). When a host tries to
       delete a tournament that already has StageEntries, Django's
       collector raises ProtectedError before any row is touched. We
       intercept that here and re-render the confirmation page with a
       user-visible message rather than letting the 500 escape.

    2. The cascade blast radius (memberships, leagues, stages, teams,
       venues, …) makes a misclick expensive. Require the host to
       re-type the tournament slug in the confirmation form before the
       POST is honoured; a mismatch re-renders the page with an inline
       error. Archive-first deletion (spec §15.4) lands in #45.

    ``http_method_names`` explicitly excludes ``delete`` because
    Django's ``DeletionMixin.delete()`` is wired to ``View.dispatch``
    independently of our ``post()`` override; leaving it enabled would
    let an authenticated host send ``DELETE /t/<slug>/delete/`` with a
    valid CSRF token and bypass BOTH the typed-slug confirmation AND
    the ProtectedError handler. We only want the browser flow (GET
    renders the page, POST performs the action).
    """

    # Intentionally drop "delete" — see class docstring.
    http_method_names = ["get", "post", "head", "options"]

    model = Tournament
    template_name = "tournament/delete.html"
    slug_field = "slug"
    slug_url_kwarg = "slug"
    success_url = "/"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.object
        ctx["nav_items"] = _nav_items(self.object)
        return ctx

    def post(self, request, *args, **kwargs):
        # Resolve the object first (same as DeleteView.post) so the
        # confirm-slug check and the template error path both have
        # self.object available.
        self.object = self.get_object()
        confirm = request.POST.get("confirm_slug", "").strip()
        if confirm != self.object.slug:
            context = self.get_context_data(object=self.object)
            context["confirm_error"] = (
                f"Type the tournament slug '{self.object.slug}' exactly to confirm."
            )
            return self.render_to_response(context)
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        try:
            return super().form_valid(form)
        except ProtectedError:
            messages.error(
                self.request,
                "This tournament cannot be deleted because it contains "
                "stage entries that reference teams with protected "
                "relationships. Withdraw or remove stage entries first, "
                "or archive the tournament instead.",
            )
            return redirect("tournament:dashboard", slug=self.object.slug)


class DashboardJumpToMatchView(EditorRequiredMixin, View):
    """POST target for the dashboard's "Enter a result" code lookup.

    Redirects to the match edit view when the code resolves in this
    tournament; flashes an error and returns to the dashboard
    otherwise. Avoids leaking match existence across tournaments.
    """

    def post(self, request, *args, **kwargs):
        code = (request.POST.get("code") or "").strip()
        if not code:
            messages.error(request, "Enter a match code.")
            return redirect("tournament:dashboard", slug=self.tournament.slug)
        exists = Match.objects.filter(
            stage__league__tournament=self.tournament,
            code=code,
        ).exists()
        if not exists:
            messages.error(request, f"No match with code {code!r} in this tournament.")
            return redirect("tournament:dashboard", slug=self.tournament.slug)
        return redirect("soccer:match_edit", slug=self.tournament.slug, code=code)
