"""Results-entry grid: the editor cockpit plus its per-row JSON submit endpoint."""

from __future__ import annotations

import datetime
from contextlib import suppress

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.generic import View

from core.mixins import EditorRequiredMixin
from soccer.inspection import team_inspection_statuses, tournament_tz
from soccer.models import LeagueInspectionProfile, Match
from soccer.services.match_writes import (
    commit_match_result_cas,
    completion_payload,
    current_state,
    parse_json_body,
    parse_score_fields,
    resolve_downstream_placeholders_best_effort,
    shadow_validate_match_payload,
)


class DashboardJumpToMatchView(EditorRequiredMixin, View):
    """POST target of the grid's "Jump to match code" form."""

    def post(self, request, *args, **kwargs):
        code = (request.POST.get("code") or "").strip()
        if not code:
            messages.error(request, "Enter a match code.")
        elif not Match.objects.filter(
            stage__league__tournament=self.tournament, code=code
        ).exists():
            messages.error(request, f"No match with code {code!r} in this tournament.")
        else:
            return redirect(self.url("soccer:match_edit", code=code))
        return redirect(self.url("soccer:results_entry"))


class MatchResultsEntryView(EditorRequiredMixin, View):
    """Scheduled matches with inline submit forms; rows with unresolved placeholders are inert."""

    def get(self, request, *args, **kwargs):
        tournament = self.tournament
        tz = tournament_tz(tournament)
        qs = (
            Match.objects.filter(
                stage__league__tournament=tournament, status=Match.Status.SCHEDULED
            )
            .select_related("home_team", "away_team", "venue", "stage__league")
            .order_by("scheduled_start", "stage__order", "sequence")
        )
        filters = self._parse_filters(request.GET, tz)
        if filters["league"]:
            qs = qs.filter(stage__league__abbrev=filters["league"])
        if filters["venue_id"] is not None:
            qs = qs.filter(venue_id=filters["venue_id"])
        if filters["day"] is not None:
            start, end = filters["day"]
            qs = qs.filter(scheduled_start__gte=start, scheduled_start__lt=end)
        rows = list(qs)
        self._annotate_rows(rows, tz)

        next_match_day = None
        if not rows and filters["date"] is not None:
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

        context = self.get_context_data(
            rows=rows,
            time_groups=self._time_groups(rows),
            total_count=len(rows),
            remaining_count=sum(1 for m in rows if m.is_submittable),
            leagues=tournament.leagues.order_by("order", "name"),
            venues=tournament.venues.order_by("name"),
            filter_league=filters["league"],
            filter_venue=filters["venue_id"],
            filter_date=filters["date"].isoformat() if filters["date"] else "all",
            active_filters=filters["active"],
            effective_date=filters["date"],
            next_match_day=next_match_day,
            display_tz=tz,
        )
        return render(request, "soccer/match_results_entry.html", context)

    @staticmethod
    def _parse_filters(params, tz):
        """League abbrev, venue id and a date window in the tournament's timezone.

        ``date`` absent / ``"all"`` / junk all mean "no date filter".
        """
        league = params.get("league") or ""
        venue_id = None
        if (venue_raw := params.get("venue") or "").isdigit():
            venue_id = int(venue_raw)
        date = day = None
        with suppress(ValueError):
            date = datetime.date.fromisoformat(params.get("date") or "")
        if date is not None:
            start = timezone.make_aware(datetime.datetime.combine(date, datetime.time.min), tz)
            day = (start, start + datetime.timedelta(days=1))
        return {
            "league": league,
            "venue_id": venue_id,
            "date": date,
            "day": day,
            "active": bool(league or venue_id is not None or date),
        }

    def _annotate_rows(self, rows, tz):
        """Per-row ``is_submittable``, ``time_label`` and soft inspection flags.

        Only leagues with an inspection profile are flagged, and only for matches on or
        before today (recording is today-only, so future rows can never be cleared).
        Statuses for all (team, day) pairs resolve in one batched call.
        """
        profiles = {
            p.league_id: p
            for p in LeagueInspectionProfile.objects.filter(league__tournament=self.tournament)
        }
        today = timezone.now().astimezone(tz).date()
        pairs, profile_by_team = set(), {}
        for m in rows:
            m.is_submittable = bool(m.home_team_id and m.away_team_id)
            local = m.scheduled_start.astimezone(tz) if m.scheduled_start else None
            m.time_label = local.strftime("%H:%M") if local else "Unscheduled"
            m.inspection_date = None
            profile = profiles.get(m.stage.league_id)
            if profile and local and local.date() <= today and m.is_submittable:
                m.inspection_date = local.date()
                for team_id in (m.home_team_id, m.away_team_id):
                    profile_by_team[team_id] = profile
                    pairs.add((team_id, m.inspection_date))
        statuses = team_inspection_statuses(pairs, profile_by_team) if pairs else {}
        for m in rows:
            m.home_inspection = m.away_inspection = None
            if m.inspection_date is not None:
                m.home_inspection = statuses[(m.home_team_id, m.inspection_date)]
                m.away_inspection = statuses[(m.away_team_id, m.inspection_date)]

    @staticmethod
    def _time_groups(rows):
        """Consecutive rows sharing a ``time_label`` (rows arrive ordered by start)."""
        groups = []
        for m in rows:
            if not groups or groups[-1]["label"] != m.time_label:
                groups.append({"label": m.time_label, "matches": []})
            groups[-1]["matches"].append(m)
        return groups


class MatchResultJSONView(EditorRequiredMixin, View):
    """Per-row CAS endpoint completing a SCHEDULED match; other transitions stay on /edit/."""

    def post(self, request, *args, **kwargs):
        match = get_object_or_404(
            Match.objects.select_related("stage__league__tournament"),
            stage__league__tournament=self.tournament,
            code=self.kwargs["code"],
        )
        edit_url = self.url("soccer:match_edit", code=match.code)
        if match.status != Match.Status.SCHEDULED:
            return JsonResponse(
                {"ok": False, "reason": "terminal", "edit_url": edit_url}, status=409
            )
        if not (match.home_team_id and match.away_team_id):
            return self._invalid({"__all__": ["match has unresolved placeholders"]})
        body = parse_json_body(request)
        if body is None:
            return self._invalid({"__all__": ["malformed body"]})
        errors = {}
        home, away, version, comment = parse_score_fields(body, errors)
        if errors:
            return self._invalid(errors)

        payload = completion_payload(match, home, away, comment, request.user)
        model_errors = shadow_validate_match_payload(match, payload)
        if model_errors:
            return self._invalid({f: list(msgs) for f, msgs in model_errors.items()})
        # The WHERE clause repeats the pre-checks so a row that changed under us
        # cannot be silently overwritten.
        committed = commit_match_result_cas(
            match=match,
            payload=payload,
            submitted_version=version,
            actor=request.user,
            extra_filters={
                "status": Match.Status.SCHEDULED,
                "home_team__isnull": False,
                "away_team__isnull": False,
            },
        )
        if not committed:
            current = Match.objects.get(pk=match.pk)
            return JsonResponse(
                {
                    "ok": False,
                    "reason": "conflict",
                    "edit_url": edit_url,
                    "current": current_state(current),
                },
                status=409,
            )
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
            }
        )

    @staticmethod
    def _invalid(errors):
        return JsonResponse({"ok": False, "reason": "invalid", "errors": errors}, status=422)
