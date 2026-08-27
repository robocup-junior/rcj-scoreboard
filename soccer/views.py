"""HTML views for the soccer app (#27)."""

from __future__ import annotations

import copy
import datetime
import json
import logging
import zoneinfo
from urllib.parse import quote

from auditlog.models import LogEntry
from django.conf import settings
from django.contrib import messages
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import F
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.generic import View

from core.mixins import EditorRequiredMixin, HostRequiredMixin
from core.models import Stage
from core.scopes import can_edit_tournament
from soccer.assignments import (
    AssignmentError,
    assign_referee,
    assignable_referees,
    assignment_warnings,
    remove_referee,
)
from soccer.forms import MatchResultForm
from soccer.inspection import team_inspection_statuses
from soccer.models import (
    LeagueInspectionProfile,
    Match,
    MatchCapabilityToken,
    MatchReferee,
    Referee,
)
from soccer.permissions import can_edit_match
from soccer.services.match_reopen import reopen_match
from soccer.services.match_writes import (
    MATCH_RESULT_AUDIT_FIELDS,
    resolve_downstream_placeholders_best_effort,
)

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = frozenset({Match.Status.CANCELLED, Match.Status.WITHDRAWN_FORFEIT})

# Extra CAS filters shared by the JSON result endpoints (the grid's per-row
# endpoint below and the referee API in soccer.api.views): require
# status=SCHEDULED and both teams resolved at the moment of the write, so a
# row that changed under the pre-checks cannot be silently overwritten (see
# ``commit_match_result_cas``). Read-only — ``commit_match_result_cas`` only
# ever ``update()``s a copy of it into its own filter dict.
SCHEDULED_RESULT_CAS_FILTERS = {
    "status": Match.Status.SCHEDULED,
    "home_team__isnull": False,
    "away_team__isnull": False,
}

# PostgreSQL int4 upper bound. Any user-supplied integer that reaches a
# CAS filter or goals field must be capped before the query: PG rejects
# out-of-range binds at the driver level and surfaces as a 500 unless
# we clamp. Used by `_coerce_nonneg_int` (JSON goals / version) and by
# `MatchReopenView._parse_version` (form version); the former returns a
# per-field error, the latter routes to the 409-conflict template.
_MAX_INT4 = 2_147_483_647


def shadow_validate_match_payload(match, payload):
    """Apply ``payload`` to a copy of ``match`` and return per-field errors.

    QuerySet.update() bypasses Match.save() and therefore the model's
    invariant checks, so write paths must run this manually before the
    CAS to surface things like the single-elim no-tie rule. The shadow
    copy keeps the caller's ``match`` reference clean for the auditlog
    diff that follows.

    Returns the dict ``Match._validation_errors()`` returns; empty when
    the payload is valid.
    """
    shadow = copy.copy(match)
    for key, value in payload.items():
        if key == "version":
            continue
        setattr(shadow, key, value)
    return shadow._validation_errors()


def commit_match_result_cas(*, match, payload, submitted_version, actor, extra_filters=None):
    """Run the optimistic-lock CAS write for a match-result update.

    Snapshots MATCH_RESULT_AUDIT_FIELDS, executes the filtered
    ``Match.objects.filter(...).update(**payload)`` inside an atomic block,
    refreshes ``match`` in place on success, and emits an explicit auditlog
    entry (``QuerySet.update()`` bypasses the auditlog pre_save signal).

    ``extra_filters`` lets the JSON endpoint require status=SCHEDULED and
    both teams resolved at the moment of the write — those keep the WHERE
    clause aligned with the endpoint's pre-checks so a stale/changed row
    cannot be silently overwritten. /edit/ does not need them; the form
    flow accepts every transition the state machine allows.

    On success: refreshes ``match`` in place from the DB and returns True.
    On a CAS miss: returns False and leaves ``match`` unchanged; callers
    that need current row state for a 409 response must re-fetch.

    A per-stage ``SELECT FOR UPDATE`` is taken before the CAS so the
    write serialises with stage-level destructive operations (unfreeze,
    fixture generation) that take the same lock. Without this, an
    editor's successful save could be immediately undone by a concurrent
    host unfreeze without the editor seeing any failure indication.
    """
    pre_cas = {f: getattr(match, f) for f in MATCH_RESULT_AUDIT_FIELDS}
    filters = {"pk": match.pk, "version": submitted_version}
    if extra_filters:
        filters.update(extra_filters)
    with transaction.atomic():
        # Stage SFU: serialise with unfreeze / fixture-generation which
        # can delete or rewrite matches on this stage. Without this,
        # a concurrent unfreeze POST can wipe the row between the CAS
        # and the editor's "Saved" response, producing silent data
        # loss. On SQLite select_for_update is a no-op; the race is
        # only fully guarded on PostgreSQL (production).
        Stage.objects.select_for_update().filter(pk=match.stage_id).get()
        updated = Match.objects.filter(**filters).update(**payload)
        if updated != 1:
            return False
        match.refresh_from_db()
        # version + updated_at always differ post-CAS so the diff is never
        # empty; auditlog-default force_log is not needed.
        changes = {
            f: [str(pre_cas[f]), str(getattr(match, f))]
            for f in MATCH_RESULT_AUDIT_FIELDS
            if pre_cas[f] != getattr(match, f)
        }
        LogEntry.objects.log_create(
            match,
            action=LogEntry.Action.UPDATE,
            actor=actor,
            changes=changes,
        )
    return True


def _coerce_nonneg_int(value, field, errors):
    """Parse a non-negative int; on failure record a field error and return None.

    Stricter than ``int(value)``: rejects bools (Python int subclass), floats,
    scientific-notation strings, leading-sign strings, and anything that would
    silently truncate or overflow. Mirrors what Django's IntegerField+MinValue
    would do via the form, since this code path is form-free.
    """
    if value is None or value == "":
        errors[field] = ["required"]
        return None
    if isinstance(value, bool):
        errors[field] = ["must be a non-negative integer"]
        return None
    if isinstance(value, int):
        n = value
    elif isinstance(value, str) and value.isdecimal():
        n = int(value)
    else:
        errors[field] = ["must be a non-negative integer"]
        return None
    if n < 0 or n > _MAX_INT4:
        errors[field] = ["must be a non-negative integer in range"]
        return None
    return n


def _int_or_none(raw):
    """Parse ``raw`` as an int, returning ``None`` for malformed input.

    ``raw`` may be a QueryDict string or a JSON-parsed value (``None``,
    list, ...), hence the ``TypeError`` clause alongside ``ValueError``.
    """
    # Two separate except clauses, not ``except (TypeError,
    # ValueError):`` — ruff 0.15 reformats the tuple form to the
    # parenless Py2-looking ``except TypeError, ValueError:`` on
    # Python 3.14, which is semantically equivalent but reads as
    # a style bug. Split clauses survive the formatter.
    try:
        return int(raw)
    except TypeError:
        return None
    except ValueError:
        return None


def _parse_body(request):
    """Return the request body as a dict, or ``None`` when it is malformed.

    ``application/json`` bodies must decode to a JSON object (``None`` for
    invalid JSON or a non-dict top level); any other content type falls back
    to ``request.POST``. Shared with the referee API
    (``soccer.api.views.MatchResultAPIView``).
    """
    if request.content_type == "application/json":
        try:
            raw = json.loads(request.body.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            return None
        return raw if isinstance(raw, dict) else None
    return request.POST


def _fetch_tournament_match(tournament, code, *select_related):
    """Fetch the match with ``code`` in ``tournament`` or raise Http404.

    Shared by every per-match view; each caller passes the ``select_related``
    set its rendering actually needs.
    """
    return get_object_or_404(
        Match.objects.select_related(*select_related),
        stage__league__tournament=tournament,
        code=code,
    )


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
            self._match_cache = _fetch_tournament_match(
                self.tournament, self.kwargs["code"], *self.match_select_related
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
        submitted_version = _int_or_none(request.POST.get("version", ""))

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


class DashboardJumpToMatchView(EditorRequiredMixin, View):
    """POST target for the results-entry grid's "Jump to match code" form.

    Redirects to the match edit view when the code resolves in this
    tournament; flashes an error and returns to the grid otherwise.
    Avoids leaking match existence across tournaments.

    The view name still says "dashboard" for backwards compatibility with
    the URL-name; the form moved into the grid header in #28.
    """

    def post(self, request, *args, **kwargs):
        code = (request.POST.get("code") or "").strip()
        grid_url = redirect("soccer:results_entry", slug=self.tournament.slug)
        if not code:
            messages.error(request, "Enter a match code.")
            return grid_url
        exists = Match.objects.filter(
            stage__league__tournament=self.tournament,
            code=code,
        ).exists()
        if not exists:
            messages.error(
                request,
                f"No match with code {code!r} in this tournament.",
            )
            return grid_url
        return redirect("soccer:match_edit", slug=self.tournament.slug, code=code)


class MatchResultsEntryView(EditorRequiredMixin, View):
    """Editor cockpit — table of scheduled matches with inline submit forms.

    The view itself only assembles the queryset + filter choices; the
    per-row submit happens via POST to MatchResultJSONView and is
    intercepted by static/js/match_results_entry.js. Matches with
    unresolved placeholders (home_team_id / away_team_id is NULL) are
    rendered inert — the template hides the form wrapper and shows
    an "Open" link to the full edit view.
    """

    def get(self, request, *args, **kwargs):
        tournament = self.tournament
        qs = (
            Match.objects.filter(
                stage__league__tournament=tournament,
                status=Match.Status.SCHEDULED,
            )
            .select_related("home_team", "away_team", "venue", "stage__league")
            .order_by("scheduled_start", "stage__order", "sequence")
        )

        league = request.GET.get("league") or ""
        venue_raw = request.GET.get("venue") or ""
        date_raw = request.GET.get("date")  # distinguish "absent" from "all"
        active_filters = False

        if league:
            qs = qs.filter(stage__league__abbrev=league)
            active_filters = True

        venue_id = None
        if venue_raw:
            try:
                venue_id = int(venue_raw)
            except ValueError:
                venue_id = None
        if venue_id is not None:
            qs = qs.filter(venue_id=venue_id)
            active_filters = True

        # Date handling:
        #   absent → no date filter (show every scheduled match)
        #   "all"  → no date filter (explicit form of the default)
        #   ISO   → filter to that date in tournament tz
        #   junk  → no date filter (treat as absent)
        # The tournament's IANA timezone — not the request/process timezone —
        # decides what "this date" means when an explicit ISO date is passed.
        # A tournament running in Europe/London should compute that day's
        # window in London-local time regardless of where the editor's
        # browser or the host happens to be.
        try:
            tz = zoneinfo.ZoneInfo(tournament.timezone)
        except zoneinfo.ZoneInfoNotFoundError:
            # Tournament.timezone has a model-level validator, but a manual DB
            # edit / fixture corruption / .update(...) bypass can persist an
            # invalid string. Falling back to UTC keeps the grid usable; the
            # broken value should be fixed by an admin. Log as warning (not
            # exception) — every grid GET on the broken tournament hits this
            # path, and a stack trace per request would drown other signals.
            logger.warning(
                "Tournament %s has invalid timezone %r; falling back to UTC",
                tournament.slug,
                tournament.timezone,
            )
            tz = zoneinfo.ZoneInfo("UTC")
        effective_date = None
        if date_raw is None or date_raw == "" or date_raw == "all":
            date_value = "all"
        else:
            try:
                effective_date = datetime.date.fromisoformat(date_raw)
                date_value = effective_date.isoformat()
                active_filters = True
            except ValueError:
                date_value = "all"

        if effective_date is not None:
            day_start = timezone.make_aware(
                datetime.datetime.combine(effective_date, datetime.time.min), tz
            )
            day_end = day_start + datetime.timedelta(days=1)
            qs = qs.filter(scheduled_start__gte=day_start, scheduled_start__lt=day_end)

        rows = list(qs)

        # Soft inspection warning (no hard block). Only leagues a Host
        # opted into inspection (those with a LeagueInspectionProfile) are
        # flagged — surfacing "missing" for every team in non-inspected
        # leagues (Entry, or any league without a profile) would be noise.
        # One query resolves the inspectable leagues' profiles for the
        # whole grid (a per-row `hasattr(league, "inspection_profile")`
        # would hit the DB per match: select_related materializes a fresh
        # League instance per row, so the reverse-OneToOne cache never
        # helps). Statuses for all (team, match-day) pairs resolve in one
        # batched call — the grid's default view is *all* dates, so a
        # per-pair helper fans out to hundreds of queries on a multi-day
        # tournament.
        profiles_by_league = {
            p.league_id: p
            for p in LeagueInspectionProfile.objects.filter(league__tournament=tournament)
        }
        # Recording is today-only, so a future match can never be
        # "cleared" ahead of time — flagging tomorrow's matches would put
        # a warning on every upcoming row and train editors to ignore the
        # marker. Mirrors the inspection dashboard's future-date clamp.
        inspection_today = timezone.now().astimezone(tz).date()

        status_pairs = set()
        profile_by_team = {}
        for m in rows:
            m.is_submittable = bool(m.home_team_id and m.away_team_id)
            if m.scheduled_start is not None:
                m.time_label = m.scheduled_start.astimezone(tz).strftime("%H:%M")
            else:
                m.time_label = "Unscheduled"

            profile = profiles_by_league.get(m.stage.league_id)
            match_date = m.scheduled_start.astimezone(tz).date() if m.scheduled_start else None
            if (
                profile is not None
                and match_date is not None
                and match_date <= inspection_today
                and m.is_submittable
            ):
                m.inspection_date = match_date
                for team_id in (m.home_team_id, m.away_team_id):
                    profile_by_team[team_id] = profile
                    status_pairs.add((team_id, match_date))
            else:
                m.inspection_date = None

        statuses = team_inspection_statuses(status_pairs, profile_by_team) if status_pairs else {}
        for m in rows:
            if m.inspection_date is not None:
                m.home_inspection = statuses[(m.home_team_id, m.inspection_date)]
                m.away_inspection = statuses[(m.away_team_id, m.inspection_date)]
            else:
                m.home_inspection = None
                m.away_inspection = None

        # Time-grouped view of the same rows. Preserves DB order so the
        # template can render groups inline without a second sort. The
        # queryset is already ordered by scheduled_start, so consecutive
        # matches share a time_label.
        time_groups = []
        current_label = None
        current_list = None
        for m in rows:
            if m.time_label != current_label:
                current_label = m.time_label
                current_list = []
                time_groups.append({"label": current_label, "matches": current_list})
            current_list.append(m)

        total_count = len(rows)
        # "Remaining" reads as "matches the editor can still score" —
        # locked rows (placeholders without resolved teams) don't count
        # toward the remaining tally because the editor can't act on
        # them from this page.
        remaining_count = sum(1 for m in rows if m.is_submittable)

        # Empty-state hint: when the date filter wiped the result set
        # (typical first-visit pattern -- date defaults to today, but
        # the tournament's matches are days out) surface the next
        # tournament-wide scheduled match day so the host has a
        # one-click jump instead of staring at "no matches".  Only
        # computed when needed (avoids the extra query on populated
        # pages).  Look across the whole tournament, ignoring any
        # league/venue filters the host already applied -- the goal
        # is "where in the calendar are matches at all", and a host
        # who narrowed by venue should still see "nothing on this
        # date for any venue you can pick".
        next_match_day = None
        if not rows and effective_date is not None:
            earliest = (
                Match.objects.filter(
                    stage__league__tournament=tournament,
                    status=Match.Status.SCHEDULED,
                    scheduled_start__isnull=False,
                )
                .order_by("scheduled_start")
                .values_list("scheduled_start", flat=True)
                .first()
            )
            if earliest is not None:
                next_match_day = earliest.astimezone(tz).date()

        return render(
            request,
            "soccer/match_results_entry.html",
            {
                "tournament": tournament,
                "rows": rows,
                "time_groups": time_groups,
                "total_count": total_count,
                "remaining_count": remaining_count,
                "leagues": tournament.leagues.order_by("order", "name"),
                "venues": tournament.venues.order_by("name"),
                "filter_league": league,
                "filter_venue": venue_id,
                "filter_date": date_value,
                "active_filters": active_filters,
                "effective_date": effective_date,
                "next_match_day": next_match_day,
                # Already-validated zoneinfo for time rendering. The
                # raw `tournament.timezone` field may legally be junk
                # (manual DB edit, fixture migration), in which case
                # `tz` is the UTC fallback computed above. Pass the
                # clean value so the template can `{% timezone %}`
                # safely without crashing on invalid input.
                "display_tz": tz,
            },
        )


class MatchResultJSONView(EditorRequiredMixin, View):
    """Per-row CAS endpoint for the results-entry grid (#28).

    POST only. Accepts JSON or form-encoded body with
    `{home_goals, away_goals, version, comment?}`. Completes the
    match (status=COMPLETED). Forfeit / cancel / reopen are
    intentionally unavailable here — those flows stay on /edit/.
    """

    def post(self, request, *args, **kwargs):
        match = _fetch_tournament_match(
            self.tournament, self.kwargs["code"], "stage__league__tournament"
        )
        # Keep ``edit_url`` percent-encoded: match codes embed "#", which is a
        # fragment delimiter in URLs — unquoting would produce a link whose
        # tail the browser treats as a fragment.
        edit_url = reverse(
            "soccer:match_edit",
            kwargs={"slug": self.tournament.slug, "code": match.code},
        )

        rejection = self._reject_preconditions(match, edit_url)
        if rejection is not None:
            return rejection

        body = _parse_body(request)
        if body is None:
            return JsonResponse(
                {"ok": False, "reason": "invalid", "errors": {"__all__": ["malformed body"]}},
                status=422,
            )

        submission, parse_errors = self._parse_submission(body)
        if parse_errors:
            return JsonResponse(
                {"ok": False, "reason": "invalid", "errors": parse_errors}, status=422
            )

        payload = self._build_completion_payload(submission, request.user, match)

        model_errors = shadow_validate_match_payload(match, payload)
        if model_errors:
            return JsonResponse(
                {
                    "ok": False,
                    "reason": "invalid",
                    "errors": {field: list(msgs) for field, msgs in model_errors.items()},
                },
                status=422,
            )

        # The extra filters keep the WHERE clause aligned with the pre-checks:
        # a row that flipped out of SCHEDULED or had its teams cleared between
        # those pre-checks and the CAS cannot be silently overwritten.
        committed = commit_match_result_cas(
            match=match,
            payload=payload,
            submitted_version=submission["version"],
            actor=request.user,
            extra_filters=SCHEDULED_RESULT_CAS_FILTERS,
        )
        if not committed:
            return self._conflict_response(match, edit_url)

        propagation_failed = not resolve_downstream_placeholders_best_effort(
            match, actor=request.user, expected_feeder_version=match.version
        )

        return JsonResponse(
            {
                "ok": True,
                "code": match.code,
                "home_goals": match.home_goals,
                "away_goals": match.away_goals,
                "home_points": match.home_points,
                "away_points": match.away_points,
                "version": match.version,
                "propagation_failed": propagation_failed,
            },
            status=200,
        )

    # -- post() helpers --------------------------------------------------

    def _reject_preconditions(self, match, edit_url):
        """Return the JSON response to send back if the match cannot be
        completed via this endpoint (terminal status, unresolved teams);
        return ``None`` otherwise.

        The grid only renders rows with status=SCHEDULED, but the JSON URL
        is reachable directly. Anything past SCHEDULED is terminal-for-this-
        endpoint — corrections go through /edit/'s richer UX. Unresolved
        placeholder rows are visible-but-inert in the grid, so a direct POST
        is also refused.
        """
        if match.status != Match.Status.SCHEDULED:
            return JsonResponse(
                {"ok": False, "reason": "terminal", "edit_url": edit_url},
                status=409,
            )
        if not (match.home_team_id and match.away_team_id):
            return JsonResponse(
                {
                    "ok": False,
                    "reason": "invalid",
                    "errors": {"__all__": ["match has unresolved placeholders"]},
                },
                status=422,
            )
        return None

    def _parse_submission(self, body):
        """Parse goals / version / comment off the request body.

        Returns (submission_dict, errors_dict). On error the dict is
        non-empty and the caller short-circuits with 422; on success
        ``errors`` is empty and ``submission`` carries clean values ready
        for payload construction.
        """
        errors = {}
        submission = {
            "home_goals": _coerce_nonneg_int(body.get("home_goals"), "home_goals", errors),
            "away_goals": _coerce_nonneg_int(body.get("away_goals"), "away_goals", errors),
            "version": _coerce_nonneg_int(body.get("version"), "version", errors),
        }
        # Preserve the raw value before defaulting so falsy non-strings
        # (False, 0, [], etc.) are caught by the type check instead of
        # silently coerced to "" by `body.get(...) or ""`.
        comment_raw = body.get("comment", "")
        if comment_raw is None:
            comment_raw = ""
        elif not isinstance(comment_raw, str):
            errors["comment"] = ["must be a string"]
        elif "\x00" in comment_raw:
            # PostgreSQL text columns reject NUL bytes; let the user see a
            # clean 422 instead of a 500 from the driver.
            errors["comment"] = ["must not contain NUL bytes"]
        submission["comment"] = comment_raw.strip()[:2000] if isinstance(comment_raw, str) else ""
        return submission, errors

    def _build_completion_payload(self, submission, user, match):
        """Translate a parsed submission into the CAS update payload."""
        hg = submission["home_goals"]
        ag = submission["away_goals"]
        # Per-league scheme (#102), inheriting the tournament's where unset.
        hp, ap = Match.auto_points_for(hg, ag, match.stage.league.scoring())
        return {
            "status": Match.Status.COMPLETED,
            "home_goals": hg,
            "away_goals": ag,
            "home_points": hp,
            "away_points": ap,
            "comment": submission["comment"],
            # Host-entered result: clear any referee-app confirmations (see
            # MatchEditView._build_payload). The grid only completes SCHEDULED
            # matches, which already carry False, so this is belt-and-braces.
            "home_confirmed": False,
            "away_confirmed": False,
            "reported_by": user,
            "reported_at": timezone.now(),
            "version": F("version") + 1,
            "updated_at": timezone.now(),
        }

    def _conflict_response(self, match, edit_url):
        """Refresh the row from the DB and render the 409 conflict body."""
        current = Match.objects.get(pk=match.pk)
        return JsonResponse(
            {
                "ok": False,
                "reason": "conflict",
                "edit_url": edit_url,
                "current": {
                    "status": current.status,
                    "home_goals": current.home_goals,
                    "away_goals": current.away_goals,
                    "version": current.version,
                },
            },
            status=409,
        )


class _RefereeAssignmentMatchMixin(MatchEditAccessMixin):
    """Visibility of MatchEditAccessMixin (an assigned referee may SEE the match,
    so a private-tournament referee gets a 403 rather than a masking 404), but the
    ACTION gate stays editors-only: assigning/removing referees is host work, so a
    referee assigned to this match must not be able to do it.
    """

    def has_required_role(self, user, tournament) -> bool:
        return can_edit_tournament(user, tournament)

    def _redirect_to_edit(self, match):
        return redirect("soccer:match_edit", slug=self.tournament.slug, code=match.code)

    def _reject_unless_scheduled(self, request, match):
        """Return a redirect-to-edit response unless ``match`` is scheduled."""
        if match.status != Match.Status.SCHEDULED:
            messages.error(
                request, "Referee assignments can only be changed for scheduled matches."
            )
            return self._redirect_to_edit(match)
        return None


class MatchRefereeAssignView(_RefereeAssignmentMatchMixin, View):
    """Host-only: assign a referee to this match (relaxed, warnings-only)."""

    def post(self, request, *args, **kwargs):
        tournament = self.tournament
        match = self.get_match()
        rejection = self._reject_unless_scheduled(request, match)
        if rejection is not None:
            return rejection
        raw_id = (request.POST.get("referee") or "").strip()
        role = request.POST.get("role", MatchReferee.Role.MAIN)
        referee = None
        if raw_id.isdigit():
            referee = Referee.objects.filter(pk=int(raw_id), tournament=tournament).first()
        if referee is None:
            messages.error(request, "Choose a referee to assign.")
            return self._redirect_to_edit(match)
        try:
            assign_referee(match, referee, role)
        except AssignmentError as exc:
            messages.error(request, str(exc))
        else:
            messages.success(request, f"Assigned {referee} to {match.code}.")
            for warning in assignment_warnings(match, referee):
                messages.warning(request, warning)
        return self._redirect_to_edit(match)


class MatchRefereeRemoveView(_RefereeAssignmentMatchMixin, View):
    """Host-only: unassign a referee from this match."""

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        rejection = self._reject_unless_scheduled(request, match)
        if rejection is not None:
            return rejection
        if remove_referee(match, self.kwargs["mr_pk"]):
            messages.success(request, "Referee unassigned.")
        return self._redirect_to_edit(match)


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
        return _fetch_tournament_match(
            self.tournament,
            self.kwargs["code"],
            "stage__league__tournament",
            "home_team",
            "away_team",
            "venue",
            "reported_by",
        )

    def _parse_version(self, post):
        value = _int_or_none(post.get("version", ""))
        if value is None:
            return None
        # PostgreSQL int4 upper bound. Out-of-range values would reach
        # the CAS filter and raise a DB-level overflow on some backends;
        # clamp here so the caller gets the same conflict path as a
        # garbage value.
        if value < 0 or value > _MAX_INT4:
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


class RefereeAppLandingView(View):
    """Fallback page for the App Link when the app is not installed.

    When the app IS installed the OS intercepts /r/<token> and this view is
    never hit. It never echoes the token into the (cacheable) HTML.
    """

    def get(self, request, token):
        resp = render(
            request,
            "soccer/referee_app_landing.html",
            {"store_url": settings.REFEREE_APP_STORE_URL},
        )
        resp["Cache-Control"] = "no-store"
        resp["Referrer-Policy"] = "no-referrer"
        return resp


def android_assetlinks(request):
    return JsonResponse(
        [
            {
                "relation": ["delegate_permission/common.handle_all_urls"],
                "target": {
                    "namespace": "android_app",
                    "package_name": settings.REFEREE_APP_ANDROID_PACKAGE,
                    "sha256_cert_fingerprints": settings.REFEREE_APP_ANDROID_SHA256_FINGERPRINTS,
                },
            }
        ],
        safe=False,
    )


def apple_app_site_association(request):
    return JsonResponse(
        {
            "applinks": {
                "apps": [],
                "details": [
                    {"appID": app_id, "paths": ["/r/*"]}
                    for app_id in settings.REFEREE_APP_IOS_APP_IDS
                ],
            }
        }
    )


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
