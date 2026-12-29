"""Per-match result entry, reopen, referee assignment and referee-app hand-off."""

from __future__ import annotations

import logging
import re
from urllib.parse import quote

from auditlog.models import LogEntry
from django.conf import settings
from django.contrib import messages
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.http import HttpResponsePermanentRedirect
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.functional import SimpleLazyObject
from django.utils.translation import get_language, gettext_lazy, ngettext
from django.utils.translation import gettext as _
from django.views.generic import View

from core.activity.audit import log_change
from core.archive import lock_tournament
from core.i18n.catalogs import ENGLISH
from core.mixins import CapabilityRequiredMixin, RoleRequiredMixin, TournamentLockedPostMixin
from core.models import League
from core.roles import Cap, Sport
from inspection.checklists import notices_for_league
from inspection.occasions import confirm_conditions_post
from inspection.rules import block_message
from soccer.forms import MatchResultForm, MatchTeamsForm
from soccer.inspection_gate import KIND
from soccer.models import Match, MatchCapabilityToken, MatchReferee, Referee
from soccer.permissions import can_edit_match
from soccer.publish import matches as publishing
from soccer.referees.assignments import (
    AssignmentError,
    ConflictNeedsConfirmation,
    PlayedNeedsConfirmation,
    assign_choices,
    assign_referee,
    assignment_warnings,
    conflict_label,
    ensure_user_assigned,
    needs_referee,
    remove_referee,
    required_referees,
    set_pinned,
)
from soccer.results.scoring import result_warnings, unconfirmed
from soccer.results.team_notes import referee_notes
from soccer.schedule import warnings as registry
from soccer.services.match_reopen import reopen_match
from soccer.services.match_teams import (
    TeamChangeError,
    TeamChangeNeedsConfirmation,
    change_teams,
    match_refusal,
    team_choices,
)
from soccer.services.match_writes import (
    cleared_payload,
    comment_marks,
    commit_match_result_cas,
    completion_payload,
    confirmation_audit,
    parse_device_time,
    parse_version,
    resolve_downstream_placeholders_best_effort,
    shadow_validate_match_payload,
)
from soccer.services.swiss_auto_pair import auto_pair_next_round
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
        "home_points": post.get("home_points", "") or None,
        "away_points": post.get("away_points", "") or None,
        "comment": post.get("comment", ""),
        "comment_teams": post.getlist("comment_teams"),
    }


class MatchMixin:
    """``get_match()`` for the ``code`` URL kwarg, scoped to ``self.tournament``."""

    match_select_related = ("stage__league__tournament",)

    def get_match(self) -> Match:
        if not hasattr(self, "_match_cache"):
            self._match_cache = get_object_or_404(
                Match.objects.select_related(*self.match_select_related),
                stage__league__tournament=self.tournament,
                number=self.kwargs["number"],
            )
        return self._match_cache

    def edit_url(self, match):
        return self.url("soccer:match_edit", number=match.number)

    def dashboard(self, warning=None):
        if warning:
            messages.warning(self.request, warning)
        return redirect(self.url("tournament:dashboard"))


class MatchEditAccessMixin(MatchMixin, RoleRequiredMixin):
    """Result staff or this match's assigned referees."""

    required_role = "result staff and this match's referees"  # not translated

    def has_required_role(self, user, tournament) -> bool:
        return can_edit_match(user, self.get_match())


class LegacyMatchCodeRedirectView(MatchEditAccessMixin, View):
    """``/matches/<code>/...`` (the stage-local code, e.g. ``SE#2:07``) to ``/matches/<n>/...``.

    Printed QR codes and bookmarks keep working. Gated like the match page itself, so it
    reveals no more than the page. 308 keeps the method, so an old form that posts still
    arrives; the query string is kept. A code that names no numbered match (unknown, or a
    bye) is a 404.
    """

    allow_when_archived = True  # writes nothing; the page it leads to refuses

    def get_match(self) -> Match:
        if not hasattr(self, "_match_cache"):
            self._match_cache = get_object_or_404(
                Match.objects.select_related(*self.match_select_related).exclude(number=None),
                stage__league__tournament=self.tournament,
                code=self.kwargs["code"],
            )
        return self._match_cache

    def get(self, request, *args, **kwargs):
        match = self.get_match()
        rest = kwargs.get("rest", "")
        if rest == "entry-row/":
            target = reverse(
                "soccer:match_entry_row",
                kwargs={"slug": self.tournament.slug, "ref": str(match.number)},
            )
        else:
            target = (
                reverse(
                    "soccer:match_edit",
                    kwargs={"slug": self.tournament.slug, "number": match.number},
                ).removesuffix("edit/")
                + rest
            )
        query = request.META.get("QUERY_STRING", "")
        url = target + (f"?{query}" if query else "")
        response = HttpResponsePermanentRedirect(url)
        response.status_code = 308
        return response

    post = get


def _revocable_tokens_text(match) -> str:
    """Plain-language count and owners of the referee-app links a revoke would cut off."""
    rows = list(
        match.capability_tokens.filter(revoked_at__isnull=True, expires_at__gt=timezone.now())
        .select_related("created_by")
        .order_by("created_at")
    )
    names = []
    for token in rows:
        who = token.created_by.get_full_name() or token.created_by.get_username()
        if who not in names:
            names.append(who)
    if not names:
        return ngettext(
            "%(count)s referee app link for this match",
            "%(count)s referee app links for this match",
            len(rows),
        ) % {"count": len(rows)}
    return ngettext(
        "%(count)s referee app link for this match, created by %(names)s",
        "%(count)s referee app links for this match, created by %(names)s",
        len(rows),
    ) % {"count": len(rows), "names": ", ".join(names)}


def _status_word(match) -> str:
    """The status inside a sentence; other languages keep the capitals of their nouns."""
    word = match.get_status_display()
    return word.lower() if get_language() == ENGLISH else word


class MatchEditView(MatchEditAccessMixin, View):
    """Per-match result entry form with optimistic-lock conflict handling."""

    match_select_related = ("stage__league__tournament", "home_team", "away_team", "field")
    capability_sport = Sport.SOCCER  # the page's ``caps``: every match is a soccer match

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        match = context["match"]
        # Consumed tokens count: they can still serve same-key replays, which revoking cuts off.
        context["has_revocable_app_tokens"] = SimpleLazyObject(
            lambda: match.capability_tokens.filter(
                revoked_at__isnull=True, expires_at__gt=timezone.now()
            ).exists()
        )
        context.update(KIND.panel(match, context["caps"], next_url=self.edit_url(match)))
        context["referee_notes"] = referee_notes(match)
        context["inspection_notices"] = (
            notices_for_league(match.stage.league) if match.status == Match.Status.SCHEDULED else []
        )
        context["revocable_app_tokens_text"] = SimpleLazyObject(
            lambda: _revocable_tokens_text(match)
        )
        if Cap.REFEREES_MANAGE in context["caps"] and match.is_assignable:
            assignees = list(
                match.match_referees.select_related("referee__person").order_by(
                    "assigned_at", "referee__person__last_name", "referee__person__first_name"
                )
            )
            choices = assign_choices(match)
            required = required_referees(match.stage)
            context["referee_section"] = {
                "assignees": [
                    {"mr": mr, "warnings": assignment_warnings(match, mr.referee)}
                    for mr in assignees
                ],
                "referee_options": [
                    (
                        c["referee"].pk,
                        f"{c['referee']} — {c['conflict']}" if c["conflict"] else str(c["referee"]),
                    )
                    for c in choices
                ],
                "conflicted": [choice for choice in choices if choice["conflict"]],
                "roles": MatchReferee.Role.choices,
                "needs_referee": needs_referee(match, len(assignees), required),
                "required": required,
            }
        if Cap.SCHEDULE_EDIT in context["caps"] and match_refusal(match) is None:
            context["team_options"] = [(team.pk, team.name) for team in team_choices(match)]
        return context

    def get(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status in TERMINAL_STATUSES:
            return render(
                request, "soccer/match_edit_terminal.html", self.get_context_data(match=match)
            )
        context = self.get_context_data(match=match, form=MatchResultForm(instance=match))
        return render(request, "soccer/match_edit.html", context)

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        resolution = request.POST.get("resolution", "manual")
        if resolution not in RESOLUTIONS:
            logger.warning("Unknown resolution %r on MatchEditView POST; using manual.", resolution)
            resolution = "manual"
        # On "Keep mine" the re-posted status may be illegal now; shadow validation decides.
        form = MatchResultForm(
            request.POST, instance=match, strict_choices=resolution != "keep_mine"
        )

        # Checked before the resolution flag: a forged keep_mine must not bump the
        # version of a terminal row via cancelled->cancelled.
        if match.status in TERMINAL_STATUSES:
            if form.stale:
                return self._render_conflict(request, match, _raw_user_submission(request.POST))
            return self.dashboard(
                _(
                    "%(match)s is %(status)s. A committee member or host "
                    "must reopen it before a new result can be entered."
                )
                % {"match": match.code, "status": match.get_status_display()}
            )

        if resolution == "use_theirs":
            messages.success(
                request, _("Kept the existing result for %(match)s.") % {"match": match.code}
            )
            return self.dashboard()
        if resolution == "keep_mine":
            if not form.is_valid():
                return self._render_conflict(request, match, _raw_user_submission(request.POST))
            # "Keep mine" keeps my submission's clock (the lost press), not this click's.
            return self._commit(
                request, match, form, request.POST.get("my_device_submitted_at", "")
            )
        if form.stale:
            return self._render_conflict(request, match, _raw_user_submission(request.POST))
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
        """409 page: current row vs the user's entry, with "Keep mine" and "Use theirs"."""
        current = Match.objects.select_related("reported_by").get(pk=match.pk)
        form = MatchResultForm(instance=current)
        # "Keep mine" re-posts the user's entry from hidden fields; the token stays the current
        # version, never the one the entry was made against, so the save lines up.
        form.initial.update({k: v for k, v in user_submission.items() if k != form.token_field})
        other_editor, other_timestamp = self._last_editor_info(current, request.user)
        # The clock of the press that lost the race goes along with "Keep mine" only.
        device_time = parse_device_time(
            request.POST.get("device_submitted_at") or request.POST.get("my_device_submitted_at")
        )
        context = self.get_context_data(
            match=current,
            form=form,
            device_time=device_time.isoformat() if device_time else "",
            user_submission=user_submission,
            other_editor=other_editor,
            other_timestamp=other_timestamp,
        )
        return render(request, "soccer/match_edit_conflict.html", context, status=409)

    def _commit(self, request, match, form, device_time_raw=None):
        cleaned = form.cleaned_data
        completing = cleaned["status"] == Match.Status.COMPLETED
        warnings = []
        if completing:
            warnings = result_warnings(
                match.stage.league.scoring(),
                cleaned["home_goals"],
                cleaned["away_goals"],
                cleaned.get("home_points"),
                cleaned.get("away_points"),
            )
        if unconfirmed(warnings, request.POST.getlist("confirm")):
            # Soft checks (#433): show them with a tick box each; the resend carries the ticks.
            context = self.get_context_data(
                match=match,
                form=form,
                pending_warnings=warnings,
                confirmed_warnings=request.POST.getlist("confirm"),
                resolution=request.POST.get("resolution", "manual"),
                my_device_submitted_at=device_time_raw or "",
            )
            return render(request, "soccer/match_edit.html", context)
        # Informational only: scores are never refused for an inspection (forfeits stay possible).
        blocks = KIND.block(match) if completing else []
        if device_time_raw is None:
            device_time_raw = request.POST.get("device_submitted_at")
        payload = self._build_payload(
            cleaned, match, request.user, parse_device_time(device_time_raw)
        )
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
            audit_extra=confirmation_audit([w["code"] for w in warnings]),
        ):
            return self._render_conflict(request, match, form.cleaned_data)
        if not resolve_downstream_placeholders_best_effort(
            match, actor=request.user, expected_feeder_version=match.version
        ):
            return self.dashboard(
                (
                    _(
                        "Result saved, but downstream bracket propagation failed for "
                        "%(match)s. Please contact an organizer."
                    )
                    if not _archived_meanwhile(match)
                    else _(
                        "Result saved, but the tournament was archived just now, so the bracket "
                        "after %(match)s was not updated. Ask an organizer to unarchive it."
                    )
                )
                % {"match": match.code}
            )
        messages.success(request, _("Result saved for %(match)s.") % {"match": match.code})
        if blocks:
            messages.warning(
                request, _("Inspection: %(message)s") % {"message": block_message(blocks)}
            )
        paired = auto_pair_next_round(match, actor=request.user)
        # A cancel stays a working change until published (P-4): the dialog reminds the host, on
        # every cancel path (this form, the automatic pairing that cancels surplus rows).
        publishing.remind_to_publish_cancels(
            request,
            match.stage,
            can_publish=Cap.SCHEDULE_EDIT in self.staff.caps(match.stage.league),
        )
        if paired is not None:
            messages.info(
                request,
                _("Round %(round)s was paired automatically. Schedule and publish its matches.")
                % {"round": paired.index},
            )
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
        return _("another user"), match.updated_at

    @staticmethod
    def _build_payload(cleaned, match, user, device_submitted_at=None):
        """A hand-entered result clears referee-app confirmations, like ``reopen_match``."""
        status = cleaned["status"]
        home, away, comment = cleaned["home_goals"], cleaned["away_goals"], cleaned["comment"]
        if status == Match.Status.COMPLETED:
            return completion_payload(
                match,
                home,
                away,
                comment,
                user,
                comment_teams=cleaned.get("comment_teams", ()),
                home_points=cleaned.get("home_points"),
                away_points=cleaned.get("away_points"),
                device_submitted_at=device_submitted_at,
            )
        payload = cleared_payload(
            status,
            home_goals=home,
            away_goals=away,
            comment=comment,
            **comment_marks(match, comment, cleaned.get("comment_teams", ())),
        )
        if status == Match.Status.FORFEITED:
            win = match.stage.league.scoring().points_win
            home_forfeits = cleaned["forfeit_side"] == "home"
            payload.update(
                home_points=0 if home_forfeits else win,
                away_points=win if home_forfeits else 0,
                reported_by=user,
                reported_at=payload["updated_at"],
                device_submitted_at=device_submitted_at,
            )
        return payload


class _RefereeAssignmentView(MatchEditAccessMixin, View):
    """Referee assignment change on a scheduled match; always redirects to /edit/."""

    required_role = "soccer committee and organizers"  # not translated

    def has_required_role(self, user, tournament) -> bool:
        return Cap.REFEREES_MANAGE in self.staff.caps(self.get_match().stage.league)

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        if match.is_assignable:
            try:
                if (response := self.change(request, match)) is not None:
                    return response
            except PlayedNeedsConfirmation as exc:
                return self.render_played_confirm(request, match, exc)
            except AssignmentError as exc:
                messages.error(request, str(exc))
        else:
            messages.error(
                request,
                _(
                    "Referee assignments can only be changed for scheduled or played matches. "
                    "%(match)s is %(status)s."
                )
                % {"match": match.code, "status": _status_word(match)},
            )
        return redirect(self.edit_url(match))

    #: The sentence on the red confirmation page: what the host is about to change.
    played_action = gettext_lazy("You are about to change the referees of %(match)s.")

    def confirm_played(self, request) -> bool:
        """The red confirmation was posted for the played-match warning (and for nothing else)."""
        return registry.PLAYED_MATCH in registry.confirmed_from_post(request.POST)

    def render_played_confirm(self, request, match, exc):
        """The red step: the match has been played, the result stays, and the host confirms."""
        context = self.get_context_data(
            match=match,
            warning=registry.sentence(registry.PLAYED_MATCH),
            action_text=self.played_action % {"match": match.code},
            posted=[
                (k, v)
                for k in ("referee", "role", "confirm_conflict")
                if (v := request.POST.get(k))
            ],
        )
        return render(request, "soccer/match_referee_played_confirm.html", context)

    def change(self, request, match):
        """Apply the change; return a response to show instead of the redirect, or None."""
        raise NotImplementedError


class MatchRefereeAssignView(_RefereeAssignmentView):
    """Assign a referee; a conflict of interest first asks for an explicit confirmation."""

    played_action = gettext_lazy("You are about to assign a referee to %(match)s.")

    def change(self, request, match):
        raw_id = (request.POST.get("referee") or "").strip()
        referee = None
        if re.fullmatch("[0-9]+", raw_id):
            referee = Referee.objects.filter(pk=int(raw_id), tournament=self.tournament).first()
        if referee is None:
            messages.error(request, _("Choose a referee to assign."))
            return None
        role = request.POST.get("role", MatchReferee.Role.MAIN)
        try:
            assign_referee(
                match,
                referee,
                role,
                actor=request.user,
                confirm_conflict=request.POST.get("confirm_conflict") == "on",
                confirm_played=self.confirm_played(request),
            )
        except ConflictNeedsConfirmation as exc:
            return self.render_confirm(request, match, exc, role)
        messages.success(
            request,
            _("Assigned %(referee)s to %(match)s.") % {"referee": referee, "match": match.code},
        )
        for warning in assignment_warnings(match, referee):
            messages.warning(request, warning)
        return None

    def render_confirm(self, request, match, exc, role):
        """The second step: names the conflict (never its reason) and asks for a tick."""
        confirm_error = None
        if request.POST.get("confirm_step"):
            confirm_error = _("Tick the box to confirm, or cancel.")
        context = self.get_context_data(
            match=match,
            referee=exc.referee,
            conflict=exc.label,
            role=role,
            confirm_error=confirm_error,
            confirm_played=self.confirm_played(request),
        )
        return render(request, "soccer/match_referee_conflict_confirm.html", context)


class MatchRefereeRemoveView(_RefereeAssignmentView):
    played_action = gettext_lazy("You are about to unassign a referee from %(match)s.")

    def change(self, request, match):
        if remove_referee(match, self.kwargs["mr_pk"], confirm_played=self.confirm_played(request)):
            messages.success(request, _("Referee unassigned."))
        return None


class MatchRefereePinView(_RefereeAssignmentView):
    """Pin or unpin an assignment (``pinned`` = ``on`` pins). The planner keeps pinned ones."""

    def change(self, request, match):
        pinned = request.POST.get("pinned") == "on"
        if set_pinned(match, self.kwargs["mr_pk"], pinned, actor=request.user):
            messages.success(
                request, _("Assignment pinned.") if pinned else _("Assignment unpinned.")
            )
        return None


class MatchTeamsView(MatchMixin, CapabilityRequiredMixin, View):
    """POST: change the teams of a match still to play (the Teams card). Warnings render the
    red "Change anyway" step, which posts the same picks back with ``confirm=1``."""

    match_select_related = ("stage__league__tournament", "home_team", "away_team")
    required_caps = Cap.SCHEDULE_EDIT

    def capability_league(self):
        return self.get_match().stage.league

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        form = MatchTeamsForm(request.POST, match=match)
        if not form.is_valid():
            messages.error(request, _("Pick the teams from the lists on the match page."))
            return redirect(self.edit_url(match))
        home, away = form.cleaned_data["home_team"], form.cleaned_data["away_team"]
        version = form.cleaned_data["version"]
        try:
            removed = change_teams(
                match, home, away, version=version, confirmed=request.POST.get("confirm") == "1"
            )
        except TeamChangeNeedsConfirmation as exc:
            context = self.get_context_data(
                match=match, warnings=exc.warnings, home=home, away=away, version=version
            )
            return render(request, "soccer/match_teams_confirm.html", context)
        except TeamChangeError as exc:
            messages.error(request, str(exc))
            return redirect(self.edit_url(match))
        if removed is None:
            messages.info(request, _("%(match)s already has these teams.") % {"match": match.code})
            return redirect(self.edit_url(match))
        text = _("Teams of %(match)s changed.") % {"match": match.code}
        if match.is_published:
            text += " " + _("Publish it to tell the teams.")
        messages.success(request, text)
        if removed:
            names = ", ".join(str(row.referee) for row in removed)
            messages.warning(
                request,
                _("Unassigned %(names)s: a conflict of interest with the new team.")
                % {"names": names},
            )
        return redirect(self.edit_url(match))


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
        if not match.is_reopenable:
            return self.dashboard(
                _(
                    "Only completed or forfeited matches can be reopened. "
                    "%(match)s is currently %(status)s."
                )
                % {"match": match.code, "status": match.get_status_display()}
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
                _("%(match)s is %(status)s and cannot be reopened.")
                % {"match": match.code, "status": match.get_status_display()}
            )
        if outcome.reason == "field_not_shared":
            messages.error(request, outcome.message)
            return self._render_confirm(request, match, conflict=False)
        if outcome.reason == "version_mismatch":
            return self._render_confirm(request, match, conflict=True)
        messages.success(request, _("Match %(match)s reopened.") % {"match": match.code})
        if outcome.toast_queued:
            messages.info(request, _("Result staff notified."))
        if outcome.propagation_failed:
            messages.warning(
                request,
                (
                    _(
                        "Downstream bracket propagation failed for %(match)s. "
                        "Please check dependent matches."
                    )
                    if not _archived_meanwhile(match)
                    else _(
                        "The tournament was archived just now, so the bracket after "
                        "%(match)s was not updated. Ask an organizer to unarchive it."
                    )
                )
                % {"match": match.code},
            )
        return self.dashboard()


def _archived_meanwhile(match) -> bool:
    """Whether the tournament is archived now: propagation then skips by design (#213), which
    is not the failure that "contact the host" means."""
    return League.objects.filter(pk=match.stage.league_id, tournament__is_archived=True).exists()


def _lock_league_for_tokens(match):
    """Serialise mint against the revoke sweep so a mint cannot land between its SELECT and UPDATE.

    The league row is the shared lock, not the match or stage: the result API locks
    tournament -> token -> stage -> match, so taking a match or stage lock before token
    rows would invert that order and risk deadlock. The tournament row comes first, as
    there, and is re-checked for an archive that landed after dispatch (#213).
    """
    lock_tournament(match.stage.league.tournament_id)
    League.objects.select_for_update().get(pk=match.stage.league_id)


class MatchCapabilityTokenCreateView(MatchEditAccessMixin, View):
    """POST-only: mint a per-match referee-app token and render the hand-off page."""

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        if match.status != Match.Status.SCHEDULED:
            messages.error(request, _("Only scheduled matches can be opened in the referee app."))
            return redirect(self.edit_url(match))
        with transaction.atomic():
            _lock_league_for_tokens(match)
            token, raw = MatchCapabilityToken.mint(
                match=match, created_by=request.user, ttl=settings.REFEREE_TOKEN_TTL
            )
            # The token model is not auditlog-registered. Log what the link is for, never its
            # selector or secret (``raw`` and ``verifier_hash`` stay out of the entry).
            log_change(
                token,
                action=LogEntry.Action.CREATE,
                actor=request.user,
                changes={
                    "match": ["None", str(match.pk)],  # not translated
                    "expires_at": ["None", str(token.expires_at)],  # not translated
                },
            )
        # The referee who opens a match in the app is assigned to it (D-W-3), through the normal
        # assignment write path. A conflict of interest never blocks: they are added, flagged,
        # and told the committee will resolve it.
        added = ensure_user_assigned(match, request.user)
        if added is not None:
            label = conflict_label(added.referee, match)
            if label:
                messages.warning(
                    request,
                    _(
                        "You were added as a referee of %(match)s, but you have a %(conflict)s "
                        "there. The conflict is flagged for the organizers to resolve."
                    )
                    % {"match": match.code, "conflict": label},
                )
            else:
                messages.info(
                    request,
                    _("You were added as a referee of %(match)s.") % {"match": match.code},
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
                log_change(
                    token,
                    action=LogEntry.Action.UPDATE,
                    actor=request.user,
                    changes={"revoked_at": ["None", str(now)]},  # not translated
                )
        if tokens:
            messages.success(
                request,
                ngettext(
                    "Revoked %(count)s referee app link.",
                    "Revoked %(count)s referee app links.",
                    len(tokens),
                )
                % {"count": len(tokens)},
            )
        else:
            messages.info(request, _("No live referee app links to revoke."))
        return redirect(self.edit_url(match))


class MatchInspectionConfirmView(TournamentLockedPostMixin, MatchEditAccessMixin, View):
    """POST: the match's referee ticks off open inspection conditions before kick-off."""

    def locked_post(self, request, *args, **kwargs):
        match = self.get_match()
        confirm_conditions_post(request, KIND, match)
        return redirect(self.edit_url(match))
