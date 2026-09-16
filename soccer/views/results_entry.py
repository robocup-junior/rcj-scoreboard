"""Results-entry grid: the editor cockpit plus its per-row JSON submit endpoint."""

from __future__ import annotations

import datetime
import json
import logging
import zoneinfo

from django.contrib import messages
from django.db.models import F
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.generic import View

from core.mixins import EditorRequiredMixin
from soccer.inspection import team_inspection_statuses
from soccer.models import LeagueInspectionProfile, Match
from soccer.services.match_writes import (
    coerce_nonneg_int,
    commit_match_result_cas,
    resolve_downstream_placeholders_best_effort,
    shadow_validate_match_payload,
)

logger = logging.getLogger(__name__)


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

    def _parse_body(self, request):
        if request.content_type == "application/json":
            try:
                raw = json.loads(request.body.decode("utf-8") or "{}")
            except json.JSONDecodeError:
                return None
            if not isinstance(raw, dict):
                return None
            return raw
        return request.POST

    def _get_match(self):
        return get_object_or_404(
            Match.objects.select_related("stage__league__tournament"),
            stage__league__tournament=self.tournament,
            code=self.kwargs["code"],
        )

    def post(self, request, *args, **kwargs):
        match = self._get_match()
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

        body = self._parse_body(request)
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
            extra_filters={
                "status": Match.Status.SCHEDULED,
                "home_team__isnull": False,
                "away_team__isnull": False,
            },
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
            "home_goals": coerce_nonneg_int(body.get("home_goals"), "home_goals", errors),
            "away_goals": coerce_nonneg_int(body.get("away_goals"), "away_goals", errors),
            "version": coerce_nonneg_int(body.get("version"), "version", errors),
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
