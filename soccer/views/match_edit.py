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
    MAX_INT4,
    commit_match_result_cas,
    resolve_downstream_placeholders_best_effort,
    shadow_validate_match_payload,
)

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = frozenset({Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT})


def _raw_user_submission(post):
    """Return a dict of the user's submission values straight from the
    POST, coerced to the shape _render_conflict expects.

    Used when rendering the conflict page BEFORE form validation —
    we cannot rely on form.cleaned_data because the form has not been
    run. Goal values are string-empty when absent; the conflict
    template's default_if_none filter renders them as "—".
    """
    return {
        "status": post.get("status", ""),
        "home_goals": post.get("home_goals", "") or None,
        "away_goals": post.get("away_goals", "") or None,
        "forfeit_side": post.get("forfeit_side", ""),
        "comment": post.get("comment", ""),
    }


class MatchEditAccessMixin(EditorRequiredMixin):
    """Grant access to a tournament editor OR a referee assigned to *this* match.

    Widens the tournament-wide editor gate (``EditorRequiredMixin`` →
    ``can_enter_results``) with a per-match grant delegated to
    :func:`soccer.permissions.can_edit_match`: a referee assigned to the
    match named in the URL passes, scoped to that one match. The match is
    loaded once here (during the role check) and cached, so view bodies
    reuse ``self.get_match()`` without a second query. A nonexistent code
    raises 404 during the role check — same leak-free outcome as before.
    """

    #: ``select_related`` used when loading the match; override per view
    #: to prefetch the relations that view renders.
    match_select_related = ("stage__league__tournament",)

    def get_match(self) -> Match:
        if not hasattr(self, "_match_cache"):
            self._match_cache = get_object_or_404(
                Match.objects.select_related(*self.match_select_related),
                stage__league__tournament=self.tournament,
                code=self.kwargs["code"],
            )
        return self._match_cache

    def _ensure_visible_or_404(self, request):
        # _RoleGuardedMixin.dispatch runs this BEFORE the role check, and
        # tournament visibility (public / region admin / membership) does not
        # include referee assignments. A referee assigned to a match in a
        # *private* tournament — the common case, since referees get a
        # Referee.user link but no TournamentMembership — would otherwise 404
        # before can_edit_match is ever consulted. Grant the assigned referee
        # visibility of THIS match: they officiate it, and can_edit_match is the
        # authorization. Overriding the documented single visibility funnel
        # (rather than dispatch) keeps the standard visibility -> auth -> role
        # chain intact — has_required_role re-checks can_edit_match — and
        # anonymous/unassigned callers fall through to the normal check, so
        # private tournaments stay leak-free (404, indistinguishable from
        # nonexistent). self.tournament is already set by the caller.
        if request.user.is_authenticated and can_edit_match(request.user, self.get_match()):
            return
        super()._ensure_visible_or_404(request)

    def has_required_role(self, user, tournament) -> bool:
        # can_edit_match already folds in the editor grant, so this fully
        # replaces (does not extend) EditorRequiredMixin.has_required_role.
        return can_edit_match(user, self.get_match())


class MatchEditView(MatchEditAccessMixin, View):
    """Per-match result entry form."""

    match_select_related = (
        "stage__league__tournament",
        "home_team",
        "away_team",
        "venue",
    )

    def get(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status in TERMINAL_STATUSES:
            return render(
                request,
                "soccer/match_edit_terminal.html",
                {"tournament": self.tournament, "match": match},
            )
        form = MatchResultForm(instance=match)
        context = {
            "tournament": self.tournament,
            "match": match,
            "form": form,
            "can_reopen": (
                match.status in (Match.Status.COMPLETED, Match.Status.FORFEITED)
                and can_edit_tournament(request.user, self.tournament)
            ),
            "can_assign": False,
        }
        if (
            can_edit_tournament(request.user, self.tournament)
            and match.status == Match.Status.SCHEDULED
        ):
            assignees = list(
                match.match_referees.select_related("referee").order_by(
                    "assigned_at", "referee__last_name", "referee__first_name"
                )
            )
            context["can_assign"] = True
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
        submitted_version = self._parse_submitted_version(request.POST)

        # Terminal matches are never editable via POST, regardless of
        # resolution flag. keep_mine/use_theirs branches must not
        # short-circuit past this check — a forged POST could otherwise
        # bump version on an already-cancelled row via the
        # cancelled→cancelled identity transition.
        if match.status in TERMINAL_STATUSES:
            # Stale POST (user's form is out of date) → render conflict
            # so they see what happened.
            if submitted_version is not None and submitted_version != match.version:
                return self._render_conflict(
                    request,
                    match,
                    _raw_user_submission(request.POST),
                )
            # Fresh POST targeting a terminal match → flash + redirect.
            # We don't render the conflict template because there is no
            # stale user submission to preserve — the user just hit Save
            # on a row whose status changed under them, and the only
            # forward path is asking a host to reopen.
            messages.warning(
                request,
                f"{match.code} is {match.get_status_display()!s}. A host "
                f"must reopen it before a new result can be entered.",
            )
            return redirect("tournament:dashboard", slug=self.tournament.slug)

        # Non-terminal from here on. Resolution dispatch can proceed.
        resolution = request.POST.get("resolution", "manual")
        if resolution not in {"manual", "keep_mine", "use_theirs"}:
            logger.warning(
                "Unknown resolution value %r on MatchEditView POST; treating as manual.",
                resolution,
            )
            resolution = "manual"

        if resolution == "use_theirs":
            messages.success(request, f"Kept the existing result for {match.code}.")
            return redirect("tournament:dashboard", slug=self.tournament.slug)

        if resolution == "keep_mine":
            return self._handle_keep_mine(request, match)

        # Pre-flight version check for non-terminal matches.
        if submitted_version is not None and submitted_version != match.version:
            return self._render_conflict(
                request,
                match,
                _raw_user_submission(request.POST),
            )

        form = MatchResultForm(request.POST, instance=match)
        if not form.is_valid():
            return render(
                request,
                "soccer/match_edit.html",
                {"tournament": self.tournament, "match": match, "form": form},
                status=200,
            )
        return self._commit_payload(request, match, form)

    def _parse_submitted_version(self, post):
        # Two separate except clauses, not ``except (TypeError,
        # ValueError):`` — ruff 0.15 reformats the tuple form to the
        # parenless Py2-looking ``except TypeError, ValueError:`` on
        # Python 3.14, which is semantically equivalent but reads as
        # a style bug. Split clauses survive the formatter.
        raw = post.get("version", "")
        try:
            return int(raw)
        except TypeError:
            return None
        except ValueError:
            return None

    def _render_conflict(self, request, match, user_submission):
        """Render the 409 template preserving the user's submission.

        The user's typed values survive in the editable form (pre-filled
        with their values) below the banner — so "Let me decide" is a
        no-click workflow: the user edits whichever field and submits
        normally. The "Keep mine" button submits the same visible form
        with ``resolution=keep_mine``; there are no redundant hidden
        user_<field> inputs.
        """
        current = Match.objects.select_related("reported_by").get(pk=match.pk)
        form = MatchResultForm(instance=current)
        # Override initial values with the user's submission so their
        # typed-in numbers survive.
        form.initial.update(
            {
                "status": user_submission.get("status"),
                "home_goals": user_submission.get("home_goals"),
                "away_goals": user_submission.get("away_goals"),
                "forfeit_side": user_submission.get("forfeit_side", ""),
                "comment": user_submission.get("comment", ""),
                "version": current.version,
            }
        )

        other_editor, other_timestamp = self._last_editor_info(current, request.user)

        context = {
            "tournament": self.tournament,
            "match": current,
            "form": form,
            "current_values": {
                "status": current.get_status_display(),
                "home_goals": current.home_goals,
                "away_goals": current.away_goals,
                "home_points": current.home_points,
                "away_points": current.away_points,
                "comment": current.comment,
            },
            "user_submission": user_submission,
            "other_editor": other_editor,
            "other_timestamp": other_timestamp,
        }
        return render(request, "soccer/match_edit_conflict.html", context, status=409)

    def _handle_keep_mine(self, request, match):
        """Resubmit the visible conflict form with strict_choices=False.

        The conflict template pre-fills the editable form with the
        user's submitted values, so the browser's POST already
        carries them. We skip MatchResultForm's usual status-choice
        filter (which would reject transitions that were valid
        against the pre-conflict state but are now illegal) and rely
        on the shadow-instance validation in _commit_payload to
        enforce the state machine.

        A still-racy write (third editor bumps version between
        render and click) re-enters the 409 flow — correct.
        """
        form = MatchResultForm(request.POST, instance=match, strict_choices=False)
        if not form.is_valid():
            # User's visible submission is invalid on its own (e.g.,
            # missing goals). Re-render the conflict page so they
            # can fix it and resubmit.
            return self._render_conflict(request, match, _raw_user_submission(request.POST))
        return self._commit_payload(request, match, form)

    def _commit_payload(self, request, match, form):
        """Run the full write path: shadow validation + CAS + placeholder.

        Shared by the "manual" (normal) POST branch and the
        "keep_mine" retry branch. Returns a response in every case
        (success redirect, validation re-render, or 409 conflict
        re-render) — callers just return the result.
        """
        submitted_version = form.cleaned_data["version"]
        payload = self._build_payload(form.cleaned_data, match, request.user)

        model_errors = shadow_validate_match_payload(match, payload)
        if model_errors:
            for field, msgs in model_errors.items():
                form_field = field if field in form.fields else None
                for msg in msgs:
                    form.add_error(form_field, msg)
            return render(
                request,
                "soccer/match_edit.html",
                {"tournament": self.tournament, "match": match, "form": form},
                status=200,
            )

        committed = commit_match_result_cas(
            match=match,
            payload=payload,
            submitted_version=submitted_version,
            actor=request.user,
        )
        if not committed:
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
        return redirect("tournament:dashboard", slug=self.tournament.slug)

    def _last_editor_info(self, match, current_user):
        """Return (editor_email, timestamp) for the conflict banner.

        Prefers the most recent django-auditlog entry on this row. If
        auditlog is empty (edge case — e.g. CAS-only writes that
        bypassed the signal), falls back to
        (match.reported_by.email, match.updated_at), but ONLY when
        reported_by is not the current viewer — otherwise the banner
        would say "updated by you" on a page that exists precisely
        because someone else updated it. Ultimate fallback is a
        generic "another editor" string.
        """
        ct = ContentType.objects.get_for_model(Match)
        entry = (
            LogEntry.objects.filter(content_type=ct, object_pk=str(match.pk))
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
        """Translate cleaned form data into a Match.update(**kwargs) dict.

        - Points are auto-computed for completed, derived from
          forfeit_side for forfeited, and cleared for scheduled/
          cancelled.
        - ``reported_by`` / ``reported_at`` are server-set when status
          leaves ``scheduled``; cleared when returning to scheduled.
        """
        status = cleaned["status"]
        hg, ag = cleaned["home_goals"], cleaned["away_goals"]
        # Points use the match's league scheme (per-league overrides, #102),
        # falling back to the tournament's scheme when the league sets none.
        scheme = match.stage.league.scoring()

        payload = {
            "status": status,
            "home_goals": hg,
            "away_goals": ag,
            "comment": cleaned["comment"],
            # Per-team confirmations are a referee-app signal about a specific
            # referee submission. A host write enters/replaces the result by
            # hand (the form does not collect them), so any prior agreement no
            # longer applies — clear both, mirroring reopen_match.
            "home_confirmed": False,
            "away_confirmed": False,
            "version": F("version") + 1,
            "updated_at": timezone.now(),
        }

        if status == Match.Status.COMPLETED:
            payload["home_points"], payload["away_points"] = Match.auto_points_for(
                hg,
                ag,
                scheme,
            )
            payload["reported_by"] = user
            payload["reported_at"] = timezone.now()
        elif status == Match.Status.FORFEITED:
            if cleaned["forfeit_side"] == "home":
                payload["home_points"] = 0
                payload["away_points"] = scheme.points_win
            else:
                payload["home_points"] = scheme.points_win
                payload["away_points"] = 0
            payload["reported_by"] = user
            payload["reported_at"] = timezone.now()
        else:  # scheduled or cancelled
            payload["home_points"] = None
            payload["away_points"] = None
            payload["reported_by"] = None
            payload["reported_at"] = None

        return payload


class _RefereeAssignmentMatchMixin(MatchEditAccessMixin):
    """Visibility of MatchEditAccessMixin (an assigned referee may SEE the match,
    so a private-tournament referee gets a 403 rather than a masking 404), but the
    ACTION gate stays editors-only: assigning/removing referees is host work, so a
    referee assigned to this match must not be able to do it.
    """

    def has_required_role(self, user, tournament) -> bool:
        return can_edit_tournament(user, tournament)


class MatchRefereeAssignView(_RefereeAssignmentMatchMixin, View):
    """Host-only: assign a referee to this match (relaxed, warnings-only)."""

    def post(self, request, *args, **kwargs):
        tournament = self.tournament
        match = self.get_match()
        if match.status != Match.Status.SCHEDULED:
            messages.error(
                request, "Referee assignments can only be changed for scheduled matches."
            )
            return redirect("soccer:match_edit", slug=tournament.slug, code=match.code)
        raw_id = (request.POST.get("referee") or "").strip()
        role = request.POST.get("role", MatchReferee.Role.MAIN)
        referee = None
        if raw_id.isdigit():
            referee = Referee.objects.filter(pk=int(raw_id), tournament=tournament).first()
        if referee is None:
            messages.error(request, "Choose a referee to assign.")
            return redirect("soccer:match_edit", slug=tournament.slug, code=match.code)
        try:
            assign_referee(match, referee, role)
        except AssignmentError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"Assigned {referee} to {match.code}.")
            for warning in assignment_warnings(match, referee):
                messages.warning(request, warning)
        return redirect("soccer:match_edit", slug=tournament.slug, code=match.code)


class MatchRefereeRemoveView(_RefereeAssignmentMatchMixin, View):
    """Host-only: unassign a referee from this match."""

    def post(self, request, *args, **kwargs):
        tournament = self.tournament
        match = self.get_match()
        if match.status != Match.Status.SCHEDULED:
            messages.error(
                request, "Referee assignments can only be changed for scheduled matches."
            )
            return redirect("soccer:match_edit", slug=tournament.slug, code=match.code)
        if remove_referee(match, self.kwargs["mr_pk"]):
            messages.success(request, "Referee unassigned.")
        return redirect("soccer:match_edit", slug=tournament.slug, code=match.code)


@method_decorator(transaction.non_atomic_requests, name="dispatch")
class MatchReopenView(HostRequiredMixin, View):
    """Host-only match-reopen flow (#29).

    GET renders the confirmation page (snapshot + warning banner +
    hidden ``version`` + CSRF form). POST calls the reopen service and
    dispatches on its outcome. Both use the same ``get_match()`` and
    the same confirm template — collapsing the original two-class
    split that had duplicated every line of queryset boilerplate.

    URL names ``soccer:match_reopen_confirm`` (GET) and
    ``soccer:match_reopen`` (POST) both route here.

    ``non_atomic_requests`` disables ATOMIC_REQUESTS for this view.
    The reopen service uses ``transaction.atomic(durable=True)`` so
    its outer block cannot live inside another atomic. Without this
    decorator, a deployment that flips ``DATABASES["default"]
    ["ATOMIC_REQUESTS"] = True`` would 500 on every reopen POST with
    ``RuntimeError: A durable atomic block cannot be nested``.
    """

    def get_match(self) -> Match:
        return get_object_or_404(
            Match.objects.select_related(
                "stage__league__tournament",
                "home_team",
                "away_team",
                "venue",
                "reported_by",
            ),
            stage__league__tournament=self.tournament,
            code=self.kwargs["code"],
        )

    def _parse_version(self, post):
        # See _parse_submitted_version for the two-clause rationale.
        raw = post.get("version", "")
        try:
            value = int(raw)
        except TypeError:
            return None
        except ValueError:
            return None
        # PostgreSQL int4 upper bound. Out-of-range values would reach
        # the CAS filter and raise a DB-level overflow on some backends;
        # clamp here so the caller gets the same conflict path as a
        # garbage value.
        if value < 0 or value > MAX_INT4:
            return None
        return value

    def _render_confirm(self, request, match, *, conflict=False, status=200):
        return render(
            request,
            "soccer/match_reopen_confirm.html",
            {
                "tournament": self.tournament,
                "match": match,
                "conflict": conflict,
            },
            status=status,
        )

    def get(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status not in (Match.Status.COMPLETED, Match.Status.FORFEITED):
            messages.warning(
                request,
                f"Only completed or forfeited matches can be reopened. "
                f"{match.code} is currently {match.get_status_display()}.",
            )
            return redirect("tournament:dashboard", slug=self.tournament.slug)
        return self._render_confirm(request, match)

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        submitted_version = self._parse_version(request.POST)

        if submitted_version is None:
            return self._render_confirm(request, match, conflict=True, status=409)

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
            return redirect("tournament:dashboard", slug=self.tournament.slug)

        if outcome.reason == "terminal_mismatch":
            messages.warning(
                request,
                f"{match.code} is {match.get_status_display()} and cannot be reopened.",
            )
            return redirect("tournament:dashboard", slug=self.tournament.slug)

        if outcome.reason == "version_mismatch":
            return self._render_confirm(request, match, conflict=True, status=409)

        # Unknown failure reason. A future service change that adds a
        # new reason string MUST update this dispatch — fail loudly
        # rather than silently fall through to a success flash.
        raise RuntimeError(f"Unknown ReopenOutcome.reason: {outcome.reason!r}")


class MatchCapabilityTokenCreateView(MatchEditAccessMixin, View):
    """POST-only: mint a per-match referee-app token and return the App Link.

    Access is per-match (MatchEditAccessMixin): a tournament editor or a
    referee assigned to this match may mint the link. The capability token,
    not this gate, scopes the resulting write to one match.
    """

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status != Match.Status.SCHEDULED:
            messages.error(request, "Only scheduled matches can be opened in the referee app.")
            return redirect("soccer:match_edit", slug=self.tournament.slug, code=match.code)
        _token, raw = MatchCapabilityToken.mint(
            match=match, created_by=request.user, ttl=settings.REFEREE_TOKEN_TTL
        )
        # Build from the route (not a hand-written path) so the URL matches the
        # `r/<token>/` pattern exactly — a missing trailing slash would trigger a
        # CommonMiddleware 301 whose redirect lacks the no-store/no-referrer
        # headers and exposes the token in the redirect log line.
        app_link = request.build_absolute_uri(reverse("referee_app_link", kwargs={"token": raw}))
        # iOS suppresses Universal Links tapped from a page on the *same* domain
        # (this handoff page is served from the scoreboard domain, same as the
        # https app_link), so the primary button uses the custom scheme instead —
        # custom schemes are exempt from that rule and always launch the
        # registered app. Security trade-off (custom schemes are not domain-
        # verified, so a local app could claim them) is documented and accepted
        # in the referee-app design spec §7. `quote(raw, safe="")` is a no-op for
        # today's `token_urlsafe` alphabet; it is kept so the link stays valid if
        # the token format ever gains characters that need percent-encoding.
        app_deeplink = f"{settings.REFEREE_APP_DEEPLINK_SCHEME}://r/{quote(raw, safe='')}"
        resp = render(
            request,
            "soccer/referee_app_handoff.html",
            {"app_link": app_link, "app_deeplink": app_deeplink, "match": match},
        )
        resp["Cache-Control"] = "no-store"
        resp["Referrer-Policy"] = "no-referrer"
        return resp
