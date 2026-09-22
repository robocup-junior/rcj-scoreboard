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
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View
from django.views.generic import FormView

from core.forms import CatigoalImportForm
from core.mixins import HostRequiredMixin, RegionAdminRequiredMixin
from core.models import League, Region
from core.scopes import can_create_tournament_in_region

SESSION_KEY = "catigoal_import"

# Live upstream fetch happens inside the web request (preview and confirm).
# Use a shorter cap than the CLI's 30s default so a slow/degraded CatiGoal
# host frees the worker sooner; the timeout surfaces as a CatigoalError ->
# form/flash error. (A fully non-blocking path would move confirm to a
# background job — deferred.)
WEB_FETCH_TIMEOUT = 20


def _blocking_warning(plan, params):
    """Operator input the plan still needs, as (field, message), or None.

    Shared by preview and confirm: confirm re-fetches the feed, so a feed that
    changed between the two steps (e.g. a newly-unresolvable team while the
    stash has no default country) must be re-gated — otherwise a blank-country
    team or a UTC-defaulted schedule would be committed without an operator
    decision."""
    if any(w.kind == "country_unresolved" for w in plan.warnings) and not params.default_country:
        return ("default_country", "Some teams have no resolvable country; pick a default country.")
    if any(w.kind == "timezone_missing" for w in plan.warnings) and not params.timezone:
        return ("timezone", "CatiGoal published no timezone for this tournament; choose one.")
    return None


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
        # .get for forward-compat: a session stashed by an older preview (before
        # this field existed) must still confirm rather than KeyError.
        import_scores=data.get("import_scores", False),
    )


class CatigoalImportPreviewView(RegionAdminRequiredMixin, FormView):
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

        blocker = _blocking_warning(plan, params)
        if blocker:
            form.add_error(*blocker)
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
            "import_scores": cd["import_scores"],
        }

        ctx = plan_to_context(plan)
        ctx["region"] = region
        ctx["raw_slug"] = raw_slug
        ctx["has_non_catigoal"] = snap.has_non_catigoal_matches
        ctx["needs_replace_ack"] = snap.has_non_catigoal_matches and not params.replace_imported
        return render(self.request, "catigoal/import_preview.html", ctx)


class CatigoalImportConfirmView(RegionAdminRequiredMixin, View):
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        stash = request.session.get(SESSION_KEY)
        if not stash:
            messages.error(request, "Import session expired; please start again.")
            return redirect("core:catigoal_import")

        # Guard against confirming a stale preview tab: the stash is keyed by a
        # single session key, so previewing tournament B in another tab would
        # let tab A's confirm button commit B. The preview page posts its slug;
        # reject if it no longer matches the current stash.
        posted_slug = request.POST.get("preview_slug")
        if posted_slug is not None and posted_slug != stash["raw_slug"]:
            messages.error(
                request,
                "This preview is out of date (a newer import was previewed). Start again.",
            )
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
        blocker = _blocking_warning(plan, params)
        if blocker:
            # The re-fetched feed changed and now needs operator input the stash
            # lacks (e.g. a newly-unresolvable team / missing timezone).
            messages.error(request, f"{blocker[1]} Start the import again.")
            return redirect("core:catigoal_import")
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
        # Redirect to the persisted slug, not raw_slug: the committer resolves
        # by CatiGoal identity, so a locally-renamed tournament keeps its slug.
        return redirect("tournament:dashboard", slug=result.tournament_slug)


class CatigoalRefreshView(HostRequiredMixin, View):
    """One-click re-sync of an already-imported CatiGoal tournament.

    Re-runs fetch -> plan -> commit using the settings persisted at import time
    (Tournament.external_ref.catigoal) plus the tournament's own region /
    timezone / points / visibility — no form, no preview. Idempotent: an
    unchanged feed is a near-zero-write re-poll, changed rows update in place,
    and results played here are never overwritten (the committer only syncs
    rows still in the SCHEDULED state). Host-only via HostRequiredMixin
    (site/region admin or tournament host); the live upstream fetch happens in
    the request, capped at WEB_FETCH_TIMEOUT like the import confirm.
    """

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        tournament = self.tournament  # resolved + access-checked by the mixin
        cat = (tournament.external_ref or {}).get("catigoal") or {}
        slug = cat.get("slug")
        if not slug:
            messages.error(request, "This tournament was not imported from CatiGoal.")
            return redirect("tournament:dashboard", slug=tournament.slug)

        from soccer.catigoal.client import CatigoalError, fetch_feed
        from soccer.catigoal.committer import ImportConflict, commit_plan
        from soccer.catigoal.dto import parse_feed
        from soccer.catigoal.params import ImportParams
        from soccer.catigoal.planner import build_plan
        from soccer.catigoal.snapshot import load_snapshot

        soccer_league = (
            tournament.leagues.filter(league_type=League.Type.SOCCER)
            .order_by("order", "name")
            .first()
        )
        scoring = soccer_league.scoring() if soccer_league is not None else None

        params = ImportParams(
            region_slug=tournament.region.slug,
            slug=slug,
            # Pin the tournament's own timezone so a feed that omits one doesn't
            # re-trigger the missing-timezone path on refresh.
            timezone=tournament.timezone,
            default_country=cat.get("default_country", ""),
            points_win=scoring.points_win if scoring is not None else tournament.points_win,
            points_draw=scoring.points_draw if scoring is not None else tournament.points_draw,
            points_loss=scoring.points_loss if scoring is not None else tournament.points_loss,
            is_public=tournament.is_public,
            import_scores=cat.get("import_scores", False),
            # A refresh only ever touches CatiGoal-keyed rows; any hand-added
            # local matches are left untouched, so allow the merge implicitly.
            replace_imported=True,
        )

        try:
            feed = parse_feed(fetch_feed(slug, timeout=WEB_FETCH_TIMEOUT))
            snap = load_snapshot(slug)
            plan = build_plan(feed, params, snap)
            result = commit_plan(plan, params, actor=request.user)
        except CatigoalError as exc:
            messages.error(request, f"Could not refresh from CatiGoal: {exc}")
            return redirect("tournament:dashboard", slug=tournament.slug)
        except ImportConflict as exc:
            messages.error(request, str(exc))
            return redirect("tournament:dashboard", slug=tournament.slug)

        messages.success(
            request,
            f"Refreshed from CatiGoal ({slug}): "
            f"{result.created.get('matches', 0)} new, "
            f"{result.updated.get('matches', 0)} updated, "
            f"{result.skipped.get('matches', 0)} unchanged.",
        )
        return redirect("tournament:dashboard", slug=result.tournament_slug)
