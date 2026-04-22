"""HTML views for the soccer app (#27)."""

from __future__ import annotations

import copy
import logging

from auditlog.models import LogEntry
from django.contrib import messages
from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.db.models import F
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.generic import View

from core.mixins import EditorRequiredMixin
from soccer.fixtures import resolve_downstream_placeholders
from soccer.forms import MatchResultForm
from soccer.models import Match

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


class MatchEditView(EditorRequiredMixin, View):
    """Per-match result entry form."""

    def get_match(self) -> Match:
        return get_object_or_404(
            Match.objects.select_related(
                "stage__league__tournament",
                "home_team",
                "away_team",
                "venue",
            ),
            stage__league__tournament=self.tournament,
            code=self.kwargs["code"],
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
        return render(
            request,
            "soccer/match_edit.html",
            {"tournament": self.tournament, "match": match, "form": form},
        )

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
            # Fresh POST targeting a terminal match → flash + redirect
            # (consistent with manual-resubmit flow from Round 2).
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
        raw = post.get("version", "")
        try:
            return int(raw)
        except TypeError, ValueError:
            return None

    def _render_conflict(self, request, match, user_submission):
        """Render the 409 template preserving the user's submission.

        Values the user typed survive in two places:

        1. The editable form below the banner (pre-filled with their
           values) — so "Let me decide" is a no-click workflow: the
           user edits whichever field and submits normally.
        2. Verbatim ``user_<field>`` hidden inputs — the server reads
           these when the user clicks "Keep mine" so stepper nudges
           in the editable form cannot drift the value.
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
        """Resubmit using the verbatim ``user_<field>`` hidden values
        from the conflict page, with the current server version.

        This path lets the editor choose to overwrite what the other
        editor wrote without having to re-type anything. A still-racy
        write (third editor bumps version between render and click)
        re-enters the 409 flow — correct.
        """
        rebuilt = {
            "version": request.POST.get("version", ""),
            "status": request.POST.get("user_status", ""),
            "home_goals": request.POST.get("user_home_goals", ""),
            "away_goals": request.POST.get("user_away_goals", ""),
            "forfeit_side": request.POST.get("user_forfeit_side", ""),
            "comment": request.POST.get("user_comment", ""),
        }
        # strict_choices=False: the status the user originally
        # submitted may not be in the CURRENT match's allowed
        # transitions (e.g., user had forfeited selected when the
        # match was scheduled; another editor then completed it —
        # forfeited is not in completed's allowed set). The ChoiceField
        # would reject it before the state machine gets a chance to
        # produce a useful error. Bypass the choice filter here; the
        # shadow-instance validation in _commit_payload still enforces
        # state-machine rules and surfaces the proper error.
        form = MatchResultForm(rebuilt, instance=match, strict_choices=False)
        if not form.is_valid():
            # The stored submission is somehow invalid — fall through
            # to the 409 render so the editor can fix it.
            return self._render_conflict(
                request,
                match,
                {
                    k: rebuilt[k]
                    for k in ["status", "home_goals", "away_goals", "forfeit_side", "comment"]
                },
            )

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

        # Shadow-instance model validation (spec §10.5, Task 6) —
        # the CAS bypasses Match.save(), so mirror the payload onto
        # an in-memory copy and run the invariant checks manually.
        shadow = copy.copy(match)
        for key, value in payload.items():
            if key == "version":
                continue
            setattr(shadow, key, value)
        model_errors = shadow._validation_errors()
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

        # Snapshot the mutable fields before the CAS for the auditlog
        # diff. version and updated_at are included explicitly: they
        # change on every CAS write and previously were omitted, which
        # required force_log=True to paper over empty diffs.
        _diff_fields = [
            "status",
            "home_goals",
            "away_goals",
            "home_points",
            "away_points",
            "comment",
            "reported_by_id",
            "reported_at",
            "version",
            "updated_at",
        ]
        pre_cas = {f: getattr(match, f) for f in _diff_fields}

        committed = False
        with transaction.atomic():
            updated = Match.objects.filter(
                pk=match.pk,
                version=submitted_version,
            ).update(**payload)
            if updated == 1:
                match.refresh_from_db()
                # Emit auditlog entry explicitly: QuerySet.update() bypasses
                # Match.save() and therefore the auditlog pre_save signal.
                # version and updated_at always differ post-CAS so the
                # changes dict is never empty — force_log is not needed.
                changes = {
                    f: [str(pre_cas[f]), str(getattr(match, f))]
                    for f in _diff_fields
                    if pre_cas[f] != getattr(match, f)
                }
                LogEntry.objects.log_create(
                    match,
                    action=LogEntry.Action.UPDATE,
                    actor=request.user,
                    changes=changes,
                )
                committed = True

        if not committed:
            return self._render_conflict(request, match, form.cleaned_data)

        # Best-effort post-commit propagation. The feeder CAS has
        # already committed by this point (its own atomic() above);
        # we must never let a downstream-resolution error surface as
        # a 500 and leave the user thinking their score did not save.
        #
        # We catch broadly here because dep.save() in the resolver can
        # raise ValidationError (model FK invariants), IntegrityError
        # (unique constraints), or any number of runtime errors under
        # concurrent auto-placement. All of those should log loudly
        # and surface as a user-visible warning, not 500.
        try:
            with transaction.atomic():
                resolve_downstream_placeholders(match, actor=request.user)
        except Exception:
            logger.exception(
                "Downstream placeholder resolution failed for feeder %s; "
                "feeder result saved, dependent matches not updated.",
                match.code,
            )
            messages.warning(
                request,
                f"Result saved, but downstream bracket propagation failed for "
                f"{match.code}. Please contact the host.",
            )
        else:
            messages.success(request, f"Result saved for {match.code}.")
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
        tournament = self.tournament

        payload = {
            "status": status,
            "home_goals": hg,
            "away_goals": ag,
            "comment": cleaned["comment"],
            "version": F("version") + 1,
            "updated_at": timezone.now(),
        }

        if status == Match.Status.COMPLETED:
            payload["home_points"], payload["away_points"] = Match.auto_points_for(
                hg,
                ag,
                tournament,
            )
            payload["reported_by"] = user
            payload["reported_at"] = timezone.now()
        elif status == Match.Status.FORFEITED:
            if cleaned["forfeit_side"] == "home":
                payload["home_points"] = 0
                payload["away_points"] = tournament.points_win
            else:
                payload["home_points"] = tournament.points_win
                payload["away_points"] = 0
            payload["reported_by"] = user
            payload["reported_at"] = timezone.now()
        else:  # scheduled or cancelled
            payload["home_points"] = None
            payload["away_points"] = None
            payload["reported_by"] = None
            payload["reported_at"] = None

        return payload
