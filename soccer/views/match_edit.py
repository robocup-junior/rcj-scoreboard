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
from django.utils.functional import SimpleLazyObject, cached_property
from django.views.generic import View

from core.activity.audit import log_change
from core.archive import lock_tournament
from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin, RoleRequiredMixin
from core.models import League
from core.roles import Cap, Sport
from inspection.points import notices_for_league
from inspection.rules import block_message
from inspection.team_notes import confirmed_notes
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
    set_pinned,
)
from soccer.results.scoring import result_warnings, unconfirmed
from soccer.schedule import warnings as registry
from soccer.schedule.timing import referees_needed
from soccer.services.match_reopen import reopen_match
from soccer.services.match_teams import (
    TeamChangeError,
    TeamChangeNeedsConfirmation,
    change_teams,
    match_refusal,
    team_choices,
)
from soccer.services.match_writes import (
    InvalidResult,
    cleared_payload,
    comment_marks,
    completion_payload,
    parse_version,
    save_result,
)
from soccer.services.result_requests import parse_device_time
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
    """``get_match()``: the match the URL names, scoped to ``self.tournament``."""

    match_select_related = ("stage__league__tournament",)

    def get_match(self) -> Match:
        return self._match

    @cached_property
    def _match(self) -> Match:
        return self.find_match(Match.objects.select_related(*self.match_select_related))

    def find_match(self, matches) -> Match:
        return get_object_or_404(
            matches,
            stage__league__tournament=self.tournament,
            number=self.kwargs["number"],
        )

    def edit_url(self, match):
        return self.url("soccer:match_edit", number=match.number)

    def confirm_page(self, match, **page):
        """The second step of a change that breaks something: ``soccer/match_confirm.html`` says
        what ``page`` holds."""
        context = self.get_context_data(match=match, **page)
        return render(self.request, "soccer/match_confirm.html", context)

    def dashboard(self, warning=None):
        if warning:
            messages.warning(self.request, warning)
        return redirect(self.url("tournament:dashboard"))


class MatchCapabilityMixin(MatchMixin, CapabilityRequiredMixin):
    """A page of one match, gated on a capability in the match's league."""

    def capability_league(self):
        return self.get_match().stage.league


class MatchEditAccessMixin(MatchMixin, RoleRequiredMixin):
    """Result staff or this match's assigned referees."""

    required_role = "result staff and this match's referees"

    def has_required_role(self) -> bool:
        return can_edit_match(self.request.user, self.get_match())


class LegacyMatchCodeRedirectView(MatchEditAccessMixin, View):
    """``/matches/<code>/...`` (the stage-local code, e.g. ``SE#2:07``) to ``/matches/<n>/...``.

    Printed QR codes and bookmarks keep working. Gated like the match page itself, so it
    reveals no more than the page. 308 keeps the method, so an old form that posts still
    arrives; the query string is kept. A code that names no numbered match (unknown, or a
    bye) is a 404.
    """

    allow_when_archived = True  # writes nothing; the page it leads to refuses

    def find_match(self, matches) -> Match:
        return get_object_or_404(
            matches.exclude(number=None),
            stage__league__tournament=self.tournament,
            code=self.kwargs["code"],
        )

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
    noun = "link" if len(rows) == 1 else "links"
    text = f"{len(rows)} referee app {noun} for this match"
    return f"{text}, created by {', '.join(names)}" if names else text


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
        context["referee_notes"] = confirmed_notes(KIND, match)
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
            required = referees_needed(match.stage)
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
                f"{match.code} is {match.get_status_display()!s}. A committee member or host "
                f"must reopen it before a new result can be entered."
            )

        if resolution == "use_theirs":
            messages.success(request, f"Kept the existing result for {match.code}.")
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
        device_time = parse_device_time(request.POST.get("device_submitted_at"))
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
            # Soft checks: show them with a tick box each; the resend carries the ticks.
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
        try:
            saved = save_result(
                match,
                payload,
                version=cleaned["version"],
                actor=request.user,
                confirmed=[w["code"] for w in warnings],
            )
        except InvalidResult as exc:
            for field, errors in exc.errors.items():
                for error in errors:
                    form.add_error(field if field in form.fields else None, error)
            return self._render_form(request, match, form)
        if saved is None:
            return self._render_conflict(request, match, cleaned)
        if saved.propagation_failed:
            return self.dashboard(
                f"Result saved, but downstream bracket propagation failed for "
                f"{match.code}. Please contact an organizer."
                if not _archived_meanwhile(match)
                else f"Result saved, but the tournament was archived just now, so the "
                f"bracket after {match.code} was not updated. Ask an organizer to unarchive it."
            )
        messages.success(request, f"Result saved for {match.code}.")
        if blocks:
            messages.warning(request, f"Inspection: {block_message(blocks)}")
        # A cancel stays a working change until published: the dialog reminds the host, on
        # every cancel path (this form, the automatic pairing that cancels surplus rows).
        publishing.remind_to_publish_cancels(
            request,
            match.stage,
            can_publish=Cap.SCHEDULE_EDIT in self.staff.caps(match.stage.league),
        )
        if saved.paired_round is not None:
            messages.info(
                request,
                f"Round {saved.paired_round.index} was paired automatically. Schedule and publish its matches.",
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
        return "another user", match.updated_at

    @staticmethod
    def _build_payload(cleaned, match, user, device_submitted_at):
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

    required_role = "soccer committee and organizers"

    def has_required_role(self) -> bool:
        return Cap.REFEREES_MANAGE in self.staff.caps(self.get_match().stage.league)

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        if match.is_assignable:
            try:
                if (response := self.change(request, match)) is not None:
                    return response
            except PlayedNeedsConfirmation:
                return self.render_played_confirm(request, match)
            except AssignmentError as exc:
                messages.error(request, str(exc))
        else:
            messages.error(
                request,
                "Referee assignments can only be changed for scheduled or played matches. "
                f"{match.code} is {match.get_status_display().lower()}.",
            )
        return redirect(self.edit_url(match))

    #: The sentence on the red confirmation page: what the host is about to change.
    played_action = "change the referees of"

    def confirm_played(self, request) -> bool:
        """The red confirmation was posted for the played-match warning (and for nothing else)."""
        return registry.PLAYED_MATCH in registry.confirmed_from_post(request.POST)

    def render_played_confirm(self, request, match):
        """The red step: the match has been played, the result stays, and the host confirms."""
        return self.confirm_page(
            match,
            question=f"Change the Referees of {match.code}?",
            heading="This needs a stronger confirmation",
            lead=f"{match.code}: {match.home_label} vs {match.away_label}",
            warning=registry.sentence(registry.PLAYED_MATCH),
            consequence=(
                f"You are about to {self.played_action} {match.code}. The confirmation is logged."
            ),
            posted=[
                *(
                    (k, v)
                    for k in ("referee", "role", "confirm_conflict")
                    if (v := request.POST.get(k))
                ),
                ("confirm_kinds", registry.PLAYED_MATCH),
            ],
            submit="Change the referees: the match was already played",
            red=True,
            confirm_red=True,
        )

    def change(self, request, match):
        """Apply the change; return a response to show instead of the redirect, or None."""
        raise NotImplementedError


class MatchRefereeAssignView(_RefereeAssignmentView):
    """Assign a referee; a conflict of interest first asks for an explicit confirmation."""

    played_action = "assign a referee to"

    def change(self, request, match):
        raw_id = (request.POST.get("referee") or "").strip()
        referee = None
        if re.fullmatch("[0-9]+", raw_id):
            referee = Referee.objects.filter(pk=int(raw_id), tournament=self.tournament).first()
        if referee is None:
            messages.error(request, "Choose a referee to assign.")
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
        except PlayedNeedsConfirmation:
            raise  # the red step is rendered by post()
        except AssignmentError as exc:
            messages.error(request, str(exc))
            return None
        messages.success(request, f"Assigned {referee} to {match.code}.")
        for warning in assignment_warnings(match, referee):
            messages.warning(request, warning)
        return None

    def render_confirm(self, request, match, exc, role):
        """The second step: names the conflict (never its reason) and asks for a tick."""
        posted = [("referee", exc.referee.pk), ("role", role), ("confirm_step", "1")]
        if self.confirm_played(request):
            posted += [("confirm_kinds", registry.PLAYED_MATCH), ("confirm_red", "1")]
        return self.confirm_page(
            match,
            question=f"Assign {exc.referee} to {match.code}?",
            lead=f"{match.home_label} vs {match.away_label}",
            warning=f"{exc.referee} has a {exc.label}.",
            consequence=(
                "Automatic scheduling never picks them for this match. Assign them only if no "
                "other referee can take it. The activity log records that you confirmed it."
            ),
            posted=posted,
            tick=(
                f"I confirm that {exc.referee} referees {match.code} despite the conflict of "
                "interest."
            ),
            tick_error=(
                "Tick the box to confirm, or cancel." if request.POST.get("confirm_step") else ""
            ),
            submit="Assign anyway",
        )


class MatchRefereeRemoveView(_RefereeAssignmentView):
    played_action = "unassign a referee from"

    def change(self, request, match):
        if remove_referee(match, self.kwargs["mr_pk"], confirm_played=self.confirm_played(request)):
            messages.success(request, "Referee unassigned.")
        return None


class MatchRefereePinView(_RefereeAssignmentView):
    """Pin or unpin an assignment (``pinned`` = ``on`` pins). The planner keeps pinned ones."""

    def change(self, request, match):
        pinned = request.POST.get("pinned") == "on"
        if set_pinned(match, self.kwargs["mr_pk"], pinned, actor=request.user):
            messages.success(request, "Assignment pinned." if pinned else "Assignment unpinned.")
        return None


class MatchTeamsView(MatchCapabilityMixin, View):
    """POST: change the teams of a match still to play (the Teams card). Warnings render the
    red "Change anyway" step, which posts the same picks back with ``confirm=1``."""

    match_select_related = ("stage__league__tournament", "home_team", "away_team")
    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        form = MatchTeamsForm(request.POST, match=match)
        if not form.is_valid():
            messages.error(request, "Pick the teams from the lists on the match page.")
            return redirect(self.edit_url(match))
        home, away = form.cleaned_data["home_team"], form.cleaned_data["away_team"]
        version = form.cleaned_data["version"]
        try:
            removed = change_teams(
                match, home, away, version=version, confirmed=request.POST.get("confirm") == "1"
            )
        except TeamChangeNeedsConfirmation as exc:
            return self.confirm_page(
                match,
                question=f"Change the teams of {match.code}?",
                lead=(
                    f"{match.home_label} vs {match.away_label} becomes "
                    f"{home.name if home else match.home_label} vs "
                    f"{away.name if away else match.away_label}."
                ),
                warnings=exc.warnings,
                posted=[
                    ("home_team", home.pk if home else ""),
                    ("away_team", away.pk if away else ""),
                    ("version", version),
                    ("confirm", "1"),
                ],
                submit="Change anyway",
                red=True,
            )
        except TeamChangeError as exc:
            messages.error(request, str(exc))
            return redirect(self.edit_url(match))
        if removed is None:
            messages.info(request, f"{match.code} already has these teams.")
            return redirect(self.edit_url(match))
        wait = " Publish it to tell the teams." if match.is_published else ""
        messages.success(request, f"Teams of {match.code} changed.{wait}")
        if removed:
            names = ", ".join(str(row.referee) for row in removed)
            messages.warning(
                request, f"Unassigned {names}: a conflict of interest with the new team."
            )
        return redirect(self.edit_url(match))


# The reopen service opens a ``durable`` transaction, which ATOMIC_REQUESTS would break.
@method_decorator(transaction.non_atomic_requests, name="dispatch")
class MatchReopenView(MatchCapabilityMixin, View):
    """GET confirms (``match_reopen_confirm``), POST reopens (``match_reopen``)."""

    match_select_related = (
        "stage__league__tournament",
        "home_team",
        "away_team",
        "field",
        "reported_by",
    )
    required_caps = Cap.RESULTS_CORRECT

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
        if outcome.reason == "field_not_shared":
            messages.error(request, outcome.message)
            return self._render_confirm(request, match, conflict=False)
        if outcome.reason == "version_mismatch":
            return self._render_confirm(request, match, conflict=True)
        messages.success(request, f"Match {match.code} reopened.")
        if outcome.toast_queued:
            messages.info(request, "Result staff notified.")
        if outcome.propagation_failed:
            messages.warning(
                request,
                f"Downstream bracket propagation failed for {match.code}. "
                f"Please check dependent matches."
                if not _archived_meanwhile(match)
                else f"The tournament was archived just now, so the bracket after "
                f"{match.code} was not updated. Ask an organizer to unarchive it.",
            )
        return self.dashboard()


def _archived_meanwhile(match) -> bool:
    """Whether the tournament is archived now: propagation then skips by design, which
    is not the failure that "contact the host" means."""
    return League.objects.filter(pk=match.stage.league_id, tournament__is_archived=True).exists()


def _lock_league_for_tokens(match):
    """Serialise mint against the revoke sweep so a mint cannot land between its SELECT and UPDATE.

    The league row is the shared lock, not the match or stage: the result API locks
    tournament -> token -> stage -> match, so taking a match or stage lock before token
    rows would invert that order and risk deadlock. The tournament row comes first, as
    there, and is re-checked for an archive that landed after dispatch.
    """
    lock_tournament(match.stage.league.tournament_id)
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
                    "match": ["None", str(match.pk)],
                    "expires_at": ["None", str(token.expires_at)],
                },
            )
        # The referee who opens a match in the app is assigned to it, through the normal
        # assignment write path. A conflict of interest never blocks: they are added, flagged,
        # and told the committee will resolve it.
        added = ensure_user_assigned(match, request.user)
        if added is not None:
            label = conflict_label(added.referee, match)
            if label:
                messages.warning(
                    request,
                    f"You were added as a referee of {match.code}, but you have a {label} "
                    "there. The conflict is flagged for the organizers to resolve.",
                )
            else:
                messages.info(request, f"You were added as a referee of {match.code}.")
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
                log_change(token, actor=request.user, changes={"revoked_at": ["None", str(now)]})
        if tokens:
            noun = "link" if len(tokens) == 1 else "links"
            messages.success(request, f"Revoked {len(tokens)} referee app {noun}.")
        else:
            messages.info(request, "No live referee app links to revoke.")
        return redirect(self.edit_url(match))


class MatchInspectionConfirmView(TournamentLockedPostMixin, MatchEditAccessMixin, View):
    """POST: the match's referee ticks off open inspection conditions before kick-off."""

    def locked_post(self, request, *args, **kwargs):
        match = self.get_match()
        KIND.confirm_posted(request, match)
        return redirect(self.edit_url(match))
