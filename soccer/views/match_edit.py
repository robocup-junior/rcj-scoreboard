"""Per-match result entry, reopen, referee assignment and referee-app hand-off."""

from __future__ import annotations

import logging
from urllib.parse import quote

from auditlog.models import LogEntry
from django.conf import settings
from django.contrib import messages
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.functional import SimpleLazyObject
from django.views.generic import View

from core.mixins import CapabilityRequiredMixin, RoleRequiredMixin
from core.models import League
from core.roles import Cap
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
from soccer.services.match_reopen import REOPENABLE_STATUSES, reopen_match
from soccer.services.match_writes import (
    cleared_payload,
    commit_match_result_cas,
    completion_payload,
    parse_version,
    resolve_downstream_placeholders_best_effort,
    shadow_validate_match_payload,
)
from soccer.views.referee_app import no_store

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = frozenset({Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT})
RESOLUTIONS = frozenset({"manual", "keep_mine", "use_theirs"})


def _raw_user_submission(post):
    """The user's typed values straight off the POST, for a conflict page rendered pre-validation."""
    return {
        "status": post.get("status", ""),
        "home_goals": post.get("home_goals", "") or None,
        "away_goals": post.get("away_goals", "") or None,
        "forfeit_side": post.get("forfeit_side", ""),
        "comment": post.get("comment", ""),
    }


class MatchMixin:
    """``get_match()`` for the ``code`` URL kwarg, scoped to ``self.tournament``."""

    match_select_related = ("stage__league__tournament",)

    def get_match(self) -> Match:
        if not hasattr(self, "_match_cache"):
            self._match_cache = get_object_or_404(
                Match.objects.select_related(*self.match_select_related),
                stage__league__tournament=self.tournament,
                code=self.kwargs["code"],
            )
        return self._match_cache

    def edit_url(self, match):
        return self.url("soccer:match_edit", code=match.code)

    def dashboard(self, warning=None):
        if warning:
            messages.warning(self.request, warning)
        return redirect(self.url("tournament:dashboard"))


class MatchEditAccessMixin(MatchMixin, RoleRequiredMixin):
    """Result staff or assigned referees; coordinators may open the assignment page."""

    required_role = "result staff, referee coordinators and this match's referees"

    def ensure_visible(self, request):
        # An assigned referee usually has no membership, so a private tournament would
        # 404 before the role check; they may see the one match they officiate.
        if request.user.is_authenticated and (
            can_edit_match(request.user, self.get_match())
            or self.has_required_role(request.user, self.tournament)
        ):
            return
        super().ensure_visible(request)

    def has_required_role(self, user, tournament) -> bool:
        match = self.get_match()
        return can_edit_match(user, match) or (
            self.request.method in ("GET", "HEAD", "OPTIONS")
            and Cap.REFEREES_MANAGE in self.staff.caps(match.stage.league)
        )


class MatchEditView(MatchEditAccessMixin, View):
    """Per-match result entry form with optimistic-lock conflict handling."""

    match_select_related = ("stage__league__tournament", "home_team", "away_team", "field")

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        match = context["match"]
        # A coordinator may open the page to assign referees without being able to score.
        context["can_enter"] = can_edit_match(self.request.user, match)
        # Consumed tokens count: they can still serve same-key replays, which revoking cuts off.
        context["has_revocable_app_tokens"] = SimpleLazyObject(
            lambda: match.capability_tokens.filter(
                revoked_at__isnull=True, expires_at__gt=timezone.now()
            ).exists()
        )
        return context

    def get(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status in TERMINAL_STATUSES:
            return render(
                request, "soccer/match_edit_terminal.html", self.get_context_data(match=match)
            )
        can_correct = Cap.RESULTS_CORRECT in self.staff.caps(match.stage.league)
        can_assign = Cap.REFEREES_MANAGE in self.staff.caps(match.stage.league)
        context = self.get_context_data(
            match=match,
            form=MatchResultForm(instance=match),
            can_reopen=can_correct and match.status in REOPENABLE_STATUSES,
            can_assign=can_assign and match.status == Match.Status.SCHEDULED,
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
        submitted = parse_version(request.POST)
        stale = submitted is not None and submitted != match.version

        # Checked before the resolution flag: a forged keep_mine must not bump the
        # version of a terminal row via cancelled->cancelled.
        if match.status in TERMINAL_STATUSES:
            if stale:
                return self._render_conflict(request, match, _raw_user_submission(request.POST))
            return self.dashboard(
                f"{match.code} is {match.get_status_display()!s}. A committee member or host "
                f"must reopen it before a new result can be entered."
            )

        resolution = request.POST.get("resolution", "manual")
        if resolution not in RESOLUTIONS:
            logger.warning("Unknown resolution %r on MatchEditView POST; using manual.", resolution)
            resolution = "manual"
        if resolution == "use_theirs":
            messages.success(request, f"Kept the existing result for {match.code}.")
            return self.dashboard()
        if resolution == "keep_mine":
            # The re-posted status may be illegal now; shadow validation decides instead.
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
        """Re-render a rejected result (form or shadow-validation errors) with 400."""
        return render(
            request,
            "soccer/match_edit.html",
            self.get_context_data(match=match, form=form),
            status=400,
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
            user_submission=user_submission,
            other_editor=other_editor,
            other_timestamp=other_timestamp,
        )
        return render(request, "soccer/match_edit_conflict.html", context, status=409)

    def _commit(self, request, match, form):
        payload = self._build_payload(form.cleaned_data, match, request.user)
        model_errors = shadow_validate_match_payload(match, payload)
        if model_errors:
            for field, errors in model_errors.items():
                for error in errors:
                    form.add_error(field if field in form.fields else None, error)
            return self._render_form(request, match, form)
        if not commit_match_result_cas(
            match=match,
            payload=payload,
            submitted_version=form.cleaned_data["version"],
            actor=request.user,
        ):
            return self._render_conflict(request, match, form.cleaned_data)
        if not resolve_downstream_placeholders_best_effort(
            match, actor=request.user, expected_feeder_version=match.version
        ):
            return self.dashboard(
                f"Result saved, but downstream bracket propagation failed for "
                f"{match.code}. Please contact the host."
            )
        messages.success(request, f"Result saved for {match.code}.")
        return self.dashboard()

    @staticmethod
    def _last_editor_info(match, current_user):
        """``(who, when)``: latest audit actor, else the reporter (unless it is the viewer)."""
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

    @staticmethod
    def _build_payload(cleaned, match, user):
        """A hand-entered result clears referee-app confirmations, like ``reopen_match``."""
        status = cleaned["status"]
        home, away, comment = cleaned["home_goals"], cleaned["away_goals"], cleaned["comment"]
        if status == Match.Status.COMPLETED:
            return completion_payload(match, home, away, comment, user)
        payload = cleared_payload(status, home_goals=home, away_goals=away, comment=comment)
        if status == Match.Status.FORFEITED:
            win = match.stage.league.scoring().points_win
            home_forfeits = cleaned["forfeit_side"] == "home"
            payload.update(
                home_points=0 if home_forfeits else win,
                away_points=win if home_forfeits else 0,
                reported_by=user,
                reported_at=payload["updated_at"],
            )
        return payload


class _RefereeAssignmentView(MatchEditAccessMixin, View):
    """Referee-coordinator assignment change on a scheduled match; always redirects to /edit/."""

    required_role = "referee coordinators, soccer committee and hosts"

    def has_required_role(self, user, tournament) -> bool:
        league = self.get_match().stage.league
        return Cap.REFEREES_MANAGE in self.staff.caps(league)

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status == Match.Status.SCHEDULED:
            self.change(request, match)
        else:
            messages.error(
                request, "Referee assignments can only be changed for scheduled matches."
            )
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


# The reopen service opens a ``durable`` transaction, which ATOMIC_REQUESTS would break.
@method_decorator(transaction.non_atomic_requests, name="dispatch")
class MatchReopenView(MatchMixin, CapabilityRequiredMixin, View):
    """GET confirms (``match_reopen_confirm``), POST reopens (``match_reopen``)."""

    match_select_related = (
        "stage__league__tournament",
        "home_team",
        "away_team",
        "field",
        "reported_by",
    )
    required_caps = Cap.RESULTS_CORRECT

    def capability_league(self):
        return self.get_match().stage.league

    def _render_confirm(self, request, match, *, conflict=False):
        return render(
            request,
            "soccer/match_reopen_confirm.html",
            self.get_context_data(match=match, conflict=conflict),
            status=409 if conflict else 200,
        )

    def get(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status not in REOPENABLE_STATUSES:
            return self.dashboard(
                f"Only completed or forfeited matches can be reopened. "
                f"{match.code} is currently {match.get_status_display()}."
            )
        return self._render_confirm(request, match)

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        submitted_version = parse_version(request.POST)
        if submitted_version is None:
            return self._render_confirm(request, match, conflict=True)
        outcome = reopen_match(match=match, actor=request.user, submitted_version=submitted_version)
        if outcome.reason == "terminal_mismatch":
            return self.dashboard(
                f"{match.code} is {match.get_status_display()} and cannot be reopened."
            )
        if outcome.reason == "version_mismatch":
            return self._render_confirm(request, match, conflict=True)
        messages.success(request, f"Match {match.code} reopened.")
        if outcome.toast_queued:
            messages.info(request, "Result staff notified.")
        if outcome.propagation_failed:
            messages.warning(
                request,
                f"Downstream bracket propagation failed for {match.code}. "
                f"Please check dependent matches.",
            )
        return self.dashboard()


def _lock_league_for_tokens(match):
    """Serialise mint against the revoke sweep so a mint cannot land between its SELECT and UPDATE.

    The league row is the shared lock, not the match or stage: the result API locks
    token -> stage -> match, so taking a match or stage lock before token rows would invert
    that order and risk deadlock.
    """
    League.objects.select_for_update().get(pk=match.stage.league_id)


class MatchCapabilityTokenCreateView(MatchEditAccessMixin, View):
    """POST-only: mint a per-match referee-app token and render the hand-off page."""

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status != Match.Status.SCHEDULED:
            messages.error(request, "Only scheduled matches can be opened in the referee app.")
            return redirect(self.edit_url(match))
        with transaction.atomic():
            _lock_league_for_tokens(match)
            _token, raw = MatchCapabilityToken.mint(
                match=match, created_by=request.user, ttl=settings.REFEREE_TOKEN_TTL
            )
        # Reversed so the link keeps its trailing slash: a CommonMiddleware 301 would log
        # the token and drop the no-store/no-referrer headers.
        app_link = request.build_absolute_uri(reverse("referee_app_link", kwargs={"token": raw}))
        # iOS suppresses Universal Links tapped from the same domain, so the primary
        # button uses the custom scheme (accepted trade-off: schemes are not domain-verified).
        app_deeplink = f"{settings.REFEREE_APP_DEEPLINK_SCHEME}://r/{quote(raw, safe='')}"
        context = {"app_link": app_link, "app_deeplink": app_deeplink, "match": match}
        return no_store(render(request, "soccer/referee_app_handoff.html", context))


class MatchCapabilityTokenRevokeView(MatchEditAccessMixin, View):
    """POST-only: revoke every unexpired referee-app token of this match (idempotent).

    All-or-nothing because the raw token is shown once and never listed, so no single token
    can be picked. Consumed tokens are swept too (they still serve same-key replays); expired
    ones are inert and skipped, keeping the count and audit trail truthful.
    """

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        now = timezone.now()
        with transaction.atomic():
            _lock_league_for_tokens(match)
            # Row locks serialise with the result API: a submission that authenticated
            # earlier re-reads revoked_at under the same lock and is refused.
            tokens = list(
                MatchCapabilityToken.objects.select_for_update().filter(
                    match=match, revoked_at__isnull=True, expires_at__gt=now
                )
            )
            MatchCapabilityToken.objects.filter(pk__in=[t.pk for t in tokens]).update(
                revoked_at=now
            )
            for token in tokens:
                # The token model is not auditlog-registered and update() skips signals.
                LogEntry.objects.log_create(
                    token,
                    action=LogEntry.Action.UPDATE,
                    actor=request.user,
                    changes={"revoked_at": ["None", str(now)]},
                )
        if tokens:
            noun = "link" if len(tokens) == 1 else "links"
            messages.success(request, f"Revoked {len(tokens)} referee app {noun}.")
        else:
            messages.info(request, "No live referee app links to revoke.")
        return redirect(self.edit_url(match))
