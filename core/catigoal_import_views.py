"""Region-admin web flow to import a CatiGoal tournament (preview -> confirm).

This is a region-level action (it creates a Tournament), gated like
TournamentCreateView. The soccer.catigoal engine is imported inside the
handlers — deferred because it is only needed when a request actually hits
these endpoints (there is no circular import; soccer.catigoal only depends
on core.models, which is loaded before this URLconf). Confirm re-runs
fetch->plan->commit from the stashed params (no fragile Plan serialization);
last_published diffing keeps a feed that changed between preview and confirm
safe.
"""

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View
from django.views.generic import FormView

from core.forms import CatigoalImportForm
from core.models import Region, RegionAdmin
from core.scopes import can_create_tournament_in_region

SESSION_KEY = "catigoal_import"

# Live upstream fetch happens inside the web request (preview and confirm).
# Use a shorter cap than the CLI's 30s default so a slow/degraded CatiGoal
# host frees the worker sooner; the timeout surfaces as a CatigoalError ->
# form/flash error. (A fully non-blocking path would move confirm to a
# background job — deferred.)
WEB_FETCH_TIMEOUT = 20


class _RegionAdminRequiredMixin(LoginRequiredMixin):
    """Login + the user must administer at least one region (or be superuser).
    Anonymous users fall through to LoginRequiredMixin's redirect."""

    def dispatch(self, request, *args, **kwargs):
        if (
            request.user.is_authenticated
            and not request.user.is_superuser
            and not RegionAdmin.objects.filter(user=request.user).exists()
        ):
            raise PermissionDenied
        return super().dispatch(request, *args, **kwargs)


def _build_params(data, raw_slug, region_slug):
    from soccer.catigoal.params import ImportParams

    return ImportParams(
        region_slug=region_slug,
        slug=raw_slug.upper(),
        timezone=data["timezone"] or None,
        default_country=data["default_country"],
        points_win=data["points_win"],
        points_draw=data["points_draw"],
        points_loss=data["points_loss"],
        is_public=data["is_public"],
        replace_imported=data["replace_imported"],
    )


class CatigoalImportPreviewView(_RegionAdminRequiredMixin, FormView):
    template_name = "catigoal/import_form.html"
    form_class = CatigoalImportForm

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs["user"] = self.request.user
        return kwargs

    def form_valid(self, form):
        from soccer.catigoal.client import CatigoalError, fetch_feed
        from soccer.catigoal.dto import parse_feed
        from soccer.catigoal.planner import build_plan
        from soccer.catigoal.presenter import plan_to_context
        from soccer.catigoal.snapshot import load_snapshot

        cd = form.cleaned_data
        raw_slug = cd["slug"].strip()
        region = cd["region"]
        params = _build_params(cd, raw_slug, region.slug)

        try:
            feed = parse_feed(fetch_feed(raw_slug, timeout=WEB_FETCH_TIMEOUT))
        except CatigoalError as exc:
            form.add_error("slug", f"Could not fetch the CatiGoal feed: {exc}")
            return self.form_invalid(form)

        snap = load_snapshot(raw_slug)
        plan = build_plan(feed, params, snap)

        flagged = [w for w in plan.warnings if w.kind == "country_unresolved"]
        if flagged and not params.default_country:
            form.add_error(
                "default_country",
                f"{len(flagged)} team(s) have no resolvable country; pick a default country.",
            )
            return self.form_invalid(form)

        if any(w.kind == "timezone_missing" for w in plan.warnings) and not params.timezone:
            form.add_error(
                "timezone",
                "CatiGoal published no timezone for this tournament; choose one.",
            )
            return self.form_invalid(form)

        self.request.session[SESSION_KEY] = {
            "raw_slug": raw_slug,
            "region_slug": region.slug,
            "timezone": cd["timezone"],
            "default_country": cd["default_country"],
            "points_win": cd["points_win"],
            "points_draw": cd["points_draw"],
            "points_loss": cd["points_loss"],
            "is_public": cd["is_public"],
            "replace_imported": cd["replace_imported"],
        }

        ctx = plan_to_context(plan)
        ctx["region"] = region
        ctx["has_non_catigoal"] = snap.has_non_catigoal_matches
        ctx["needs_replace_ack"] = snap.has_non_catigoal_matches and not params.replace_imported
        return render(self.request, "catigoal/import_preview.html", ctx)


class CatigoalImportConfirmView(_RegionAdminRequiredMixin, View):
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        stash = request.session.get(SESSION_KEY)
        if not stash:
            messages.error(request, "Import session expired; please start again.")
            return redirect("core:catigoal_import")

        region = get_object_or_404(Region, slug=stash["region_slug"])
        if not can_create_tournament_in_region(request.user, region):
            raise PermissionDenied

        from soccer.catigoal.client import CatigoalError, fetch_feed
        from soccer.catigoal.committer import ImportConflict, commit_plan
        from soccer.catigoal.dto import parse_feed
        from soccer.catigoal.planner import build_plan
        from soccer.catigoal.snapshot import load_snapshot

        raw_slug = stash["raw_slug"]
        params = _build_params(stash, raw_slug, region.slug)

        try:
            feed = parse_feed(fetch_feed(raw_slug, timeout=WEB_FETCH_TIMEOUT))
        except CatigoalError as exc:
            messages.error(request, f"Could not fetch the CatiGoal feed: {exc}")
            return redirect("core:catigoal_import")

        snap = load_snapshot(raw_slug)
        if snap.has_non_catigoal_matches and not params.replace_imported:
            messages.error(
                request,
                "This tournament has local non-CatiGoal matches; enable the "
                "merge option and try again.",
            )
            return redirect("core:catigoal_import")

        plan = build_plan(feed, params, snap)
        try:
            result = commit_plan(plan, params, actor=request.user)
        except ImportConflict as exc:
            messages.error(request, str(exc))
            return redirect("core:catigoal_import")
        request.session.pop(SESSION_KEY, None)

        messages.success(
            request,
            f"Imported {result.created.get('matches', 0)} new match(es) from "
            f"CatiGoal ({raw_slug}).",
        )
        return redirect("tournament:dashboard", slug=raw_slug.lower())
