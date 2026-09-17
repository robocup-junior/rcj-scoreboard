"""Per-match result entry, reopen, referee assignment and referee-app hand-off."""

from __future__ import annotations

import logging
from urllib.parse import quote

from auditlog.models import LogEntry
from django.conf import settings
from django.contrib import messages
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import F
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.generic import View

from core.mixins import EditorRequiredMixin, HostRequiredMixin
from core.scopes import can_edit_tournament
from soccer.assignments import (
    AssignmentError,
    assign_referee,
    assignable_referees,
    assignment_warnings,
    remove_referee,
)
from soccer.forms import MatchResultForm
from soccer.models import Match, MatchCapabilityToken, MatchReferee, Referee
from soccer.permissions import can_edit_match
from soccer.services.match_reopen import reopen_match
from soccer.services.match_writes import (
    commit_match_result_cas,
    completion_payload,
    parse_version,
    resolve_downstream_placeholders_best_effort,
    shadow_validate_match_payload,
)

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = frozenset({Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT})
REOPENABLE_STATUSES = frozenset({Match.Status.COMPLETED, Match.Status.FORFEITED})


def _raw_user_submission(post):
    """The user's typed values straight off the POST, for a conflict page rendered pre-validation."""
    return {
        "status": post.get("status", ""),
        "home_goals": post.get("home_goals", "") or None,
        "away_goals": post.get("away_goals", "") or None,
        "forfeit_side": post.get("forfeit_side", ""),
        "comment": post.get("comment", ""),
    }


class MatchEditAccessMixin(EditorRequiredMixin):
    """Tournament editors OR a referee assigned to *this* match (``can_edit_match``)."""

    match_select_related = ("stage__league__tournament",)

    def get_match(self) -> Match:
        if not hasattr(self, "_match_cache"):
            self._match_cache = get_object_or_404(
                Match.objects.select_related(*self.match_select_related),
                stage__league__tournament=self.tournament,
                code=self.kwargs["code"],
            )
        return self._match_cache

    def ensure_visible(self, request):
        # An assigned referee usually has no TournamentMembership, so a private
        # tournament would 404 before the role check ever ran; grant them visibility
        # of the one match they officiate. Everyone else keeps the leak-free 404.
        if request.user.is_authenticated and can_edit_match(request.user, self.get_match()):
            return
        super().ensure_visible(request)

    def has_required_role(self, user, tournament) -> bool:
        return can_edit_match(user, self.get_match())

    def edit_url(self, match):
        return self.url("soccer:match_edit", code=match.code)

    def dashboard(self):
        return redirect(self.url("tournament:dashboard"))


class MatchEditView(MatchEditAccessMixin, View):
    """Per-match result entry form with optimistic-lock conflict handling."""

    match_select_related = ("stage__league__tournament", "home_team", "away_team", "venue")

    def get(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status in TERMINAL_STATUSES:
            return render(
                request, "soccer/match_edit_terminal.html", self.get_context_data(match=match)
            )
        is_host = can_edit_tournament(request.user, self.tournament)
        context = self.get_context_data(
            match=match,
            form=MatchResultForm(instance=match),
            can_reopen=match.status in REOPENABLE_STATUSES and is_host,
            can_assign=is_host and match.status == Match.Status.SCHEDULED,
        )
        if context["can_assign"]:
            assignees = match.match_referees.select_related("referee").order_by(
                "assigned_at", "referee__last_name", "referee__first_name"
            )
            context["referee_section"] = {
                "assignees": [
                    {"mr": mr, "warnings": assignment_warnings(match, mr.referee)}
                    for mr in assignees
                ],
                "assignable": assignable_referees(match),
                "roles": MatchReferee.Role.choices,
            }
        return render(request, "soccer/match_edit.html", context)

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        submitted_version = parse_version(request.POST)
        stale = submitted_version != match.version

        # Terminal rows are never writable, whatever the resolution flag says: a
        # forged keep_mine could otherwise bump version via cancelled->cancelled.
        if match.status in TERMINAL_STATUSES:
            if stale:
                return self._render_conflict(request, match, _raw_user_submission(request.POST))
            messages.warning(
                request,
                f"{match.code} is {match.get_status_display()!s}. A host "
                f"must reopen it before a new result can be entered.",
            )
            return self.dashboard()

        resolution = request.POST.get("resolution", "manual")
        if resolution not in {"manual", "keep_mine", "use_theirs"}:
            logger.warning(
                "Unknown resolution value %r on MatchEditView POST; treating as manual.",
                resolution,
            )
            resolution = "manual"
        if resolution == "use_theirs":
            messages.success(request, f"Kept the existing result for {match.code}.")
            return self.dashboard()
        if resolution == "keep_mine":
            # The conflict page re-posts the user's values; skip the status-choice filter
            # (valid pre-conflict, maybe illegal now) and let shadow validation decide.
            form = MatchResultForm(request.POST, instance=match, strict_choices=False)
            if not form.is_valid():
                return self._render_conflict(request, match, _raw_user_submission(request.POST))
            return self._commit(request, match, form)
        if stale:
            return self._render_conflict(request, match, _raw_user_submission(request.POST))
        form = MatchResultForm(request.POST, instance=match)
        if not form.is_valid():
            return self._render_form(request, match, form)
        return self._commit(request, match, form)

    def _render_form(self, request, match, form):
        return render(
            request, "soccer/match_edit.html", self.get_context_data(match=match, form=form)
        )

    def _render_conflict(self, request, match, user_submission):
        """409 page: current row vs the user's entry, with the form pre-filled from the latter."""
        current = Match.objects.select_related("reported_by").get(pk=match.pk)
        form = MatchResultForm(instance=current)
        form.initial.update({**user_submission, "version": current.version})
        other_editor, other_timestamp = self._last_editor_info(current, request.user)
        context = self.get_context_data(
            match=current,
            form=form,
            current_values={
                "status": current.get_status_display(),
                "home_goals": current.home_goals,
                "away_goals": current.away_goals,
                "home_points": current.home_points,
                "away_points": current.away_points,
                "comment": current.comment,
            },
            user_submission=user_submission,
            other_editor=other_editor,
            other_timestamp=other_timestamp,
        )
        return render(request, "soccer/match_edit_conflict.html", context, status=409)

    def _commit(self, request, match, form):
        payload = self._build_payload(form.cleaned_data, match, request.user)
        model_errors = shadow_validate_match_payload(match, payload)
        if model_errors:
            for fld, msgs in model_errors.items():
                for msg in msgs:
                    form.add_error(fld if fld in form.fields else None, msg)
            return self._render_form(request, match, form)
        if not commit_match_result_cas(
            match=match,
            payload=payload,
            submitted_version=form.cleaned_data["version"],
            actor=request.user,
        ):
            return self._render_conflict(request, match, form.cleaned_data)
        if resolve_downstream_placeholders_best_effort(
            match, actor=request.user, expected_feeder_version=match.version
        ):
            messages.success(request, f"Result saved for {match.code}.")
        else:
            messages.warning(
                request,
                f"Result saved, but downstream bracket propagation failed for "
                f"{match.code}. Please contact the host.",
            )
        return self.dashboard()

    def _last_editor_info(self, match, current_user):
        """``(who, when)`` for the conflict banner: latest audit actor, else the reporter
        (unless that is the viewer), else a generic label."""
        entry = (
            LogEntry.objects.filter(
                content_type=ContentType.objects.get_for_model(Match), object_pk=str(match.pk)
            )
            .select_related("actor")
            .order_by("-timestamp")
            .first()
        )
        if entry and entry.actor:
            return entry.actor.email, entry.timestamp
        if match.reported_by and match.reported_by != current_user:
            return match.reported_by.email, match.updated_at
        return "another editor", match.updated_at

    def _build_payload(self, cleaned, match, user):
        """CAS payload for the submitted status; a hand-entered result clears referee-app
        confirmations, mirroring ``reopen_match``."""
        status = cleaned["status"]
        hg, ag, comment = cleaned["home_goals"], cleaned["away_goals"], cleaned["comment"]
        if status == Match.Status.COMPLETED:
            return completion_payload(match, hg, ag, comment, user)
        now = timezone.now()
        payload = {
            "status": status,
            "home_goals": hg,
            "away_goals": ag,
            "comment": comment,
            "home_confirmed": False,
            "away_confirmed": False,
            "home_points": None,
            "away_points": None,
            "reported_by": None,
            "reported_at": None,
            "version": F("version") + 1,
            "updated_at": now,
        }
        if status == Match.Status.FORFEITED:
            win = match.stage.league.scoring().points_win
            home_forfeits = cleaned["forfeit_side"] == "home"
            payload.update(
                home_points=0 if home_forfeits else win,
                away_points=win if home_forfeits else 0,
                reported_by=user,
                reported_at=now,
            )
        return payload


class _RefereeAssignmentView(MatchEditAccessMixin, View):
    """Host-only referee assignment change on a scheduled match; always redirects to /edit/."""

    def has_required_role(self, user, tournament) -> bool:
        return can_edit_tournament(user, tournament)

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status != Match.Status.SCHEDULED:
            messages.error(
                request, "Referee assignments can only be changed for scheduled matches."
            )
        else:
            self.change(request, match)
        return redirect(self.edit_url(match))

    def change(self, request, match):
        raise NotImplementedError


class MatchRefereeAssignView(_RefereeAssignmentView):
    def change(self, request, match):
        raw_id = (request.POST.get("referee") or "").strip()
        referee = None
        if raw_id.isdigit():
            referee = Referee.objects.filter(pk=int(raw_id), tournament=self.tournament).first()
        if referee is None:
            messages.error(request, "Choose a referee to assign.")
            return
        try:
            assign_referee(match, referee, request.POST.get("role", MatchReferee.Role.MAIN))
        except AssignmentError as exc:
            messages.error(request, str(exc))
            return
        messages.success(request, f"Assigned {referee} to {match.code}.")
        for warning in assignment_warnings(match, referee):
            messages.warning(request, warning)


class MatchRefereeRemoveView(_RefereeAssignmentView):
    def change(self, request, match):
        if remove_referee(match, self.kwargs["mr_pk"]):
            messages.success(request, "Referee unassigned.")


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class MatchReopenView(HostRequiredMixin, View):
    """GET confirms, POST reopens (``soccer:match_reopen_confirm`` / ``soccer:match_reopen``).

    ``non_atomic_requests`` because the reopen service opens a ``durable`` transaction,
    which would raise under ``ATOMIC_REQUESTS``.
    """

    def get_match(self) -> Match:
        return get_object_or_404(
            Match.objects.select_related(
                "stage__league__tournament", "home_team", "away_team", "venue", "reported_by"
            ),
            stage__league__tournament=self.tournament,
            code=self.kwargs["code"],
        )

    def _render_confirm(self, request, match, *, conflict=False):
        return render(
            request,
            "soccer/match_reopen_confirm.html",
            self.get_context_data(match=match, conflict=conflict),
            status=409 if conflict else 200,
        )

    def _dashboard_with_warning(self, request, text):
        messages.warning(request, text)
        return redirect(self.url("tournament:dashboard"))

    def get(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status not in REOPENABLE_STATUSES:
            return self._dashboard_with_warning(
                request,
                f"Only completed or forfeited matches can be reopened. "
                f"{match.code} is currently {match.get_status_display()}.",
            )
        return self._render_confirm(request, match)

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        submitted_version = parse_version(request.POST)
        if submitted_version is None:
            return self._render_confirm(request, match, conflict=True)
        outcome = reopen_match(match=match, actor=request.user, submitted_version=submitted_version)
        if outcome.ok:
            messages.success(request, f"Match {match.code} reopened.")
            if outcome.toast_queued:
                messages.info(request, "Editor notified.")
            if outcome.propagation_failed:
                messages.warning(
                    request,
                    f"Downstream bracket propagation failed for {match.code}. "
                    f"Please check dependent matches.",
                )
            return redirect(self.url("tournament:dashboard"))
        if outcome.reason == "terminal_mismatch":
            return self._dashboard_with_warning(
                request, f"{match.code} is {match.get_status_display()} and cannot be reopened."
            )
        if outcome.reason == "version_mismatch":
            return self._render_confirm(request, match, conflict=True)
        raise RuntimeError(f"Unknown ReopenOutcome.reason: {outcome.reason!r}")


class MatchCapabilityTokenCreateView(MatchEditAccessMixin, View):
    """POST-only: mint a per-match referee-app token and render the hand-off page."""

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status != Match.Status.SCHEDULED:
            messages.error(request, "Only scheduled matches can be opened in the referee app.")
            return redirect(self.edit_url(match))
        _token, raw = MatchCapabilityToken.mint(
            match=match, created_by=request.user, ttl=settings.REFEREE_TOKEN_TTL
        )
        # Reverse the route so the link keeps its trailing slash: a CommonMiddleware 301
        # would log the token and drop the no-store/no-referrer headers.
        app_link = request.build_absolute_uri(reverse("referee_app_link", kwargs={"token": raw}))
        # iOS suppresses Universal Links tapped from the same domain, so the primary
        # button uses the custom scheme (accepted trade-off: schemes are not domain-verified).
        app_deeplink = f"{settings.REFEREE_APP_DEEPLINK_SCHEME}://r/{quote(raw, safe='')}"
        resp = render(
            request,
            "soccer/referee_app_handoff.html",
            {"app_link": app_link, "app_deeplink": app_deeplink, "match": match},
        )
        resp["Cache-Control"] = "no-store"
        resp["Referrer-Policy"] = "no-referrer"
        return resp
