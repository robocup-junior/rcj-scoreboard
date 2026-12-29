"""CatiGoal import: region-admin preview -> confirm, and the host's one-click refresh.

Confirm re-runs fetch -> plan -> commit from the stashed form data instead of
serialising the Plan; last_published diffing keeps a feed that changed between
preview and confirm safe.
"""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views import View
from django.views.generic import FormView

from core.activity.audit import import_context
from core.forms.catigoal import CatigoalImportForm
from core.mixins import CapabilityRequiredMixin, RegionAdminDenied, RegionAdminRequiredMixin
from core.models import League
from core.regions import REGIONS
from core.roles import Cap
from core.scopes import can_create_tournament_in_region
from core.web.crud import FailedSaveStatusMixin
from soccer.catigoal.client import CatigoalError, fetch_feed
from soccer.catigoal.committer import ImportConflict, commit_plan
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.params import ImportParams
from soccer.catigoal.plan import FIELD_NOT_USABLE
from soccer.catigoal.planner import build_plan
from soccer.catigoal.presenter import plan_to_context
from soccer.catigoal.snapshot import load_snapshot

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


def _plan(slug, params):
    """``(plan, snapshot)`` for the live feed; raises CatigoalError."""
    feed = parse_feed(fetch_feed(slug, timeout=WEB_FETCH_TIMEOUT))
    snapshot = load_snapshot(slug)
    return build_plan(feed, params, snapshot), snapshot


def _blocking_warning(plan, params):
    """``(field, message)`` for operator input the plan still needs, else None.

    Confirm re-fetches the feed, so it re-runs this gate: a feed that changed
    since the preview must not commit blank countries or a UTC-defaulted schedule.
    """
    kinds = {w.kind for w in plan.warnings}
    if "country_unresolved" in kinds and not params.default_country:
        return (
            "default_country",
            _("Some teams have no resolvable country; pick a default country."),
        )
    if "timezone_missing" in kinds and not params.timezone:
        return ("timezone", _("CatiGoal published no timezone for this tournament; choose one."))
    return None


_MAX_WARNINGS_SHOWN = 5


def _events_note(result) -> str:
    made, changed = result.created.get("events", 0), result.updated.get("events", 0)
    if not (made or changed):
        return ""
    note = _(
        "Non-match calendar items: %(made)s new, %(changed)s updated (drafts, nobody is told yet)."
    ) % {"made": made, "changed": changed}
    if rooms := result.new_locations:
        added = ngettext(
            "Added %(n)s new location: %(names)s.",
            "Added %(n)s new locations: %(names)s.",
            len(rooms),
        ) % {"n": len(rooms), "names": ", ".join(rooms)}
        note += f" {added}"
    return f" {note}"


def _interviews_notice(request, result):
    """C-PUB-3: interviews are imported as internal drafts; say so after the import."""
    if result.created.get("events", 0) or result.updated.get("events", 0):
        messages.info(
            request,
            _("Imported interviews are internal. Check them, then publish them by hand."),
        )


def _report_field_warnings(request, plan, result):
    """Matches imported without their field because their league may not use it.

    Confirm and refresh both plan from a fresh snapshot right before committing, so the
    plan holds most refusals (a field restricted after the preview included) and the
    committer only those restricted while the plan was built.
    """
    warnings = [w for w in plan.warnings if w.kind == FIELD_NOT_USABLE] + result.warnings
    if not warnings:
        return
    shown = " ".join(w.message for w in warnings[:_MAX_WARNINGS_SHOWN])
    more = len(warnings) - _MAX_WARNINGS_SHOWN
    if more > 0:
        shown = _("%(items)s (and %(n)s more)") % {"items": shown, "n": more}
    messages.warning(request, shown)


def _build_params(data, raw_slug, region_slug):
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
        params = _build_params(cd, raw_slug, region)
        try:
            plan, snapshot = _plan(raw_slug, params)
        except CatigoalError as exc:
            form.add_error(
                "slug",
                _("Could not fetch the CatiGoal feed: %(problem)s") % {"problem": exc},
            )
            return self.form_invalid(form)
        blocker = _blocking_warning(plan, params)
        if blocker:
            form.add_error(*blocker)
            return self.form_invalid(form)

        self.request.session[SESSION_KEY] = {
            "raw_slug": raw_slug,
            "region_slug": region,
            **{name: cd[name] for name in _STASHED_FIELDS},
        }
        has_local = snapshot.has_non_catigoal_matches
        ctx = {
            **plan_to_context(plan),
            "region": REGIONS[region],
            "raw_slug": raw_slug,
            "has_non_catigoal": has_local,
            "needs_replace_ack": has_local and not params.replace_imported,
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
            return _restart(request, _("Import session expired; please start again."))
        # One stash per session: a stale preview tab must not confirm a newer preview.
        posted_slug = request.POST.get("preview_slug")
        if posted_slug is not None and posted_slug != stash["raw_slug"]:
            return _restart(
                request,
                _("This preview is out of date (a newer import was previewed). Start again."),
            )
        region = stash["region_slug"]
        if region not in REGIONS:
            raise PermissionDenied
        if not can_create_tournament_in_region(request.user, region):
            raise RegionAdminDenied(
                _("Only region admins of %(region)s and site admins can import there.")
                % {"region": REGIONS[region].name}
            )

        raw_slug = stash["raw_slug"]
        params = _build_params(stash, raw_slug, region)
        try:
            plan, snapshot = _plan(raw_slug, params)
        except CatigoalError as exc:
            return _restart(
                request, _("Could not fetch the CatiGoal feed: %(problem)s") % {"problem": exc}
            )
        if snapshot.has_non_catigoal_matches and not params.replace_imported:
            return _restart(
                request,
                _(
                    "This tournament has local non-CatiGoal matches; enable the "
                    "merge option and try again."
                ),
            )
        blocker = _blocking_warning(plan, params)
        if blocker:
            return _restart(request, f"{blocker[1]} {_('Start the import again.')}")
        try:
            with import_context("catigoal"):
                result = commit_plan(plan, params, actor=request.user)
        except ImportConflict as exc:
            return _restart(request, str(exc))
        request.session.pop(SESSION_KEY, None)

        made = result.created.get("matches", 0)
        imported = ngettext(
            "Imported %(n)s new match(es) from CatiGoal (%(slug)s).",
            "Imported %(n)s new match(es) from CatiGoal (%(slug)s).",
            made,
        ) % {"n": made, "slug": raw_slug}
        messages.success(request, imported + _events_note(result))
        _report_field_warnings(request, plan, result)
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
            messages.error(request, _("This tournament was not imported from CatiGoal."))
            return dashboard

        soccer_league = (
            tournament.leagues.filter(league_type=League.Type.SOCCER)
            .order_by("order", "name")
            .first()
        )
        scoring = soccer_league.scoring() if soccer_league is not None else tournament
        params = ImportParams(
            region_slug=tournament.region,
            slug=slug,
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
            plan = _plan(slug, params)[0]
            with import_context("catigoal_refresh"):
                result = commit_plan(plan, params, actor=request.user)
        except CatigoalError as exc:
            messages.error(
                request, _("Could not refresh from CatiGoal: %(problem)s") % {"problem": exc}
            )
            return dashboard
        except ImportConflict as exc:
            messages.error(request, str(exc))
            return dashboard

        messages.success(
            request,
            _(
                "Refreshed from CatiGoal (%(slug)s): %(made)s new, %(changed)s updated, "
                "%(same)s unchanged."
            )
            % {
                "slug": slug,
                "made": result.created.get("matches", 0),
                "changed": result.updated.get("matches", 0),
                "same": result.skipped.get("matches", 0),
            }
            + _events_note(result),
        )
        _report_field_warnings(request, plan, result)
        _interviews_notice(request, result)
        return redirect("tournament:dashboard", slug=result.tournament_slug)
