"""CatiGoal import: region-admin preview -> confirm, and the host's one-click refresh.

Confirm re-runs fetch -> plan -> commit from the stashed form data instead of
serialising the Plan; last_published diffing keeps a feed that changed between
preview and confirm safe.
"""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.views import View
from django.views.generic import FormView

from core.activity.audit import import_context
from core.mixins import CapabilityRequiredMixin, RegionAdminDenied, RegionAdminRequiredMixin
from core.models import League
from core.regions import REGIONS
from core.roles import Cap
from core.scopes import can_create_tournament_in_region
from core.web.crud import FailedSaveStatusMixin
from soccer.catigoal import service
from soccer.catigoal.client import CatigoalError
from soccer.catigoal.committer import ImportConflict
from soccer.catigoal.forms import CatigoalImportForm
from soccer.catigoal.plan import FIELD_NOT_USABLE, ImportParams
from soccer.catigoal.presenter import plan_to_context

SESSION_KEY = "catigoal_import"

# The upstream fetch blocks a web worker, so cap it below the CLI's 30s.
WEB_FETCH_TIMEOUT = 20

_STASHED_FIELDS = (
    "timezone",
    "default_country",
    "points_win",
    "points_draw",
    "points_loss",
    "is_public",
    "replace_imported",
    "import_scores",
)


_MAX_WARNINGS_SHOWN = 5


def _events_note(result) -> str:
    made, changed = result.created.get("events", 0), result.updated.get("events", 0)
    if not (made or changed):
        return ""
    note = f" Non-match calendar items: {made} new, {changed} updated (drafts, nobody is told yet)."
    if rooms := result.new_locations:
        noun = "location" if len(rooms) == 1 else "locations"
        note += f" Added {len(rooms)} new {noun}: {', '.join(rooms)}."
    return note


INTERVIEWS_INTERNAL = "Imported interviews are internal. Check them, then publish them by hand."


def _interviews_notice(request, result):
    """Interviews are imported as internal drafts; say so after the import."""
    if result.created.get("events", 0) or result.updated.get("events", 0):
        messages.info(request, INTERVIEWS_INTERNAL)


def _report_warnings(request, result):
    """Matches imported without their field because their league may not use it, and calendar
    items left alone because they were edited here."""
    warnings = [w for w in result.plan.warnings if w.kind == FIELD_NOT_USABLE] + result.warnings
    if not warnings:
        return
    shown = " ".join(w.message for w in warnings[:_MAX_WARNINGS_SHOWN])
    more = len(warnings) - _MAX_WARNINGS_SHOWN
    messages.warning(request, shown + (f" (and {more} more)" if more > 0 else ""))


def _build_params(data, region_slug):
    return ImportParams(
        region_slug=region_slug,
        timezone=data["timezone"] or None,
        default_country=data["default_country"] or None,
        points_win=data["points_win"],
        points_draw=data["points_draw"],
        points_loss=data["points_loss"],
        is_public=data["is_public"],
        replace_imported=data["replace_imported"],
        # A stash from before this field existed must still confirm.
        import_scores=data.get("import_scores", False),
    )


class CatigoalImportPreviewView(RegionAdminRequiredMixin, FailedSaveStatusMixin, FormView):
    template_name = "catigoal/import_form.html"
    form_class = CatigoalImportForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "user": self.request.user}

    def form_valid(self, form):
        cd = form.cleaned_data
        raw_slug = cd["slug"].strip()
        region = cd["region"]
        params = _build_params(cd, region)
        try:
            feed = service.read_feed(raw_slug, timeout=WEB_FETCH_TIMEOUT)
        except CatigoalError as exc:
            form.add_error("slug", f"Could not fetch the CatiGoal feed: {exc}")
            return self.form_invalid(form)
        plan = service.preview(feed, params)
        if plan.blockers:
            form.add_error(*plan.blockers[0])
            return self.form_invalid(form)

        self.request.session[SESSION_KEY] = {
            "raw_slug": raw_slug,
            "region_slug": region,
            **{name: cd[name] for name in _STASHED_FIELDS},
        }
        ctx = {
            **plan_to_context(plan),
            "region": REGIONS[region],
            "raw_slug": raw_slug,
            "has_non_catigoal": plan.has_local_matches,
            "needs_replace_ack": plan.has_local_matches and not params.replace_imported,
        }
        return render(self.request, "catigoal/import_preview.html", ctx)


def _restart(request, message):
    messages.error(request, message)
    return redirect("core:catigoal_import")


class CatigoalImportConfirmView(RegionAdminRequiredMixin, View):
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        stash = request.session.get(SESSION_KEY)
        if not stash:
            return _restart(request, "Import session expired; please start again.")
        # One stash per session: a stale preview tab must not confirm a newer preview.
        posted_slug = request.POST.get("preview_slug")
        if posted_slug is not None and posted_slug != stash["raw_slug"]:
            return _restart(
                request, "This preview is out of date (a newer import was previewed). Start again."
            )
        region = stash["region_slug"]
        if region not in REGIONS:
            raise PermissionDenied
        if not can_create_tournament_in_region(request.user, region):
            raise RegionAdminDenied(
                f"Only region admins of {REGIONS[region].name} and site admins can import there."
            )

        raw_slug = stash["raw_slug"]
        params = _build_params(stash, region)
        try:
            feed = service.read_feed(raw_slug, timeout=WEB_FETCH_TIMEOUT)
            with import_context("catigoal"):
                result = service.run(feed, params, actor=request.user)
        except CatigoalError as exc:
            return _restart(request, f"Could not fetch the CatiGoal feed: {exc}")
        except service.ImportBlocked as exc:
            return _restart(request, f"{exc} Start the import again.")
        except ImportConflict as exc:
            return _restart(request, str(exc))
        request.session.pop(SESSION_KEY, None)

        messages.success(
            request,
            f"Imported {result.created.get('matches', 0)} new match(es) from "
            f"CatiGoal ({raw_slug})." + _events_note(result),
        )
        _report_warnings(request, result)
        _interviews_notice(request, result)
        # The committer resolves by CatiGoal identity, so a renamed tournament keeps its slug.
        return redirect("tournament:dashboard", slug=result.tournament_slug)


class CatigoalRefreshView(CapabilityRequiredMixin, View):
    """Re-sync an imported tournament from the settings persisted at import time.

    No preview: an unchanged feed is a near no-op and results played here are
    never overwritten (the committer only syncs still-scheduled rows).
    """

    required_caps = Cap.TOURNAMENT_CATIGOAL_REFRESH
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        tournament = self.tournament
        dashboard = redirect("tournament:dashboard", slug=tournament.slug)
        cat = (tournament.external_ref or {}).get("catigoal") or {}
        slug = cat.get("slug")
        if not slug:
            messages.error(request, "This tournament was not imported from CatiGoal.")
            return dashboard

        soccer_league = (
            tournament.leagues.filter(league_type=League.Type.SOCCER)
            .order_by("order", "name")
            .first()
        )
        scoring = soccer_league.scoring() if soccer_league is not None else tournament
        params = ImportParams(
            region_slug=tournament.region,
            # Pinned so a feed without a timezone does not re-trigger the missing-timezone gate.
            timezone=tournament.timezone,
            default_country=cat.get("default_country", ""),
            points_win=scoring.points_win,
            points_draw=scoring.points_draw,
            points_loss=scoring.points_loss,
            is_public=tournament.is_public,
            import_scores=cat.get("import_scores", False),
            # Refresh only touches CatiGoal-keyed rows, so hand-added matches are safe.
            replace_imported=True,
        )
        try:
            feed = service.read_feed(slug, timeout=WEB_FETCH_TIMEOUT)
            with import_context("catigoal_refresh"):
                result = service.run(feed, params, actor=request.user)
        except CatigoalError as exc:
            messages.error(request, f"Could not refresh from CatiGoal: {exc}")
            return dashboard
        except ImportConflict as exc:
            messages.error(request, str(exc))
            return dashboard

        messages.success(
            request,
            f"Refreshed from CatiGoal ({slug}): "
            f"{result.created.get('matches', 0)} new, "
            f"{result.updated.get('matches', 0)} updated, "
            f"{result.skipped.get('matches', 0)} unchanged." + _events_note(result),
        )
        _report_warnings(request, result)
        _interviews_notice(request, result)
        return redirect("tournament:dashboard", slug=result.tournament_slug)
