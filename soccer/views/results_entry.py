"""Results-entry grid: the results desk plus its per-row JSON submit endpoint."""

from __future__ import annotations

import datetime
from contextlib import suppress
from itertools import groupby
from operator import attrgetter
from urllib.parse import urlencode

from django.contrib import messages
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.generic import View

from core.concurrency import Stale, check_token
from core.mixins import CapabilityRequiredMixin
from core.models import League, tournament_tz
from core.numbering import natural_name_key
from core.roles import Cap, Sport
from core.scopes import leagues_for
from core.setup.todo import TodoContext, league_todo, tournament_next_step
from core.teams.reach import attach_reach
from core.web.nav import safe_next_url
from core.web.widgets import league_label
from inspection.rules import block_message
from inspection.service import (
    day_bounds,
    tournament_today,
)
from soccer.inspection_gate import KIND
from soccer.match_numbers import find_match
from soccer.models import Match
from soccer.results.scoring import result_rule, result_text, result_warnings, unconfirmed
from soccer.services.match_writes import (
    SCHEDULED_WITH_TEAMS,
    commit_match_result_cas,
    completion_payload,
    confirmation_audit,
    current_state,
    invalid_response,
    parse_confirmed,
    parse_device_time,
    parse_json_body,
    parse_optional_points,
    parse_score_fields,
    resolve_downstream_placeholders_best_effort,
    result_body,
    shadow_validate_match_payload,
)
from soccer.services.swiss_auto_pair import auto_pair_next_round
from soccer.views.match_edit import MatchMixin
from soccer.views.progress import SCORE_SEPARATOR


def annotate_entry_rows(tournament, rows, tz):
    """Per-row ``row_state``, ``is_submittable``, ``time_label``, result text and soft
    inspection flags.

    ``row_state`` is ``enterable`` (scheduled, both teams), ``waiting`` (scheduled, a team
    still a placeholder) or ``scored`` (anything reported).

    Only profiled leagues are flagged, through the one resolver (``inspection.rules``).
    In daily mode a future day is not flagged: recording is today-only, so it could never be
    cleared ahead of time.
    """
    today = tournament_today(tournament)
    for m in rows:
        scheduled = m.status == Match.Status.SCHEDULED
        m.is_submittable = scheduled and bool(m.home_team_id and m.away_team_id)
        m.row_state = "scored" if not scheduled else "enterable" if m.is_submittable else "waiting"
        has_result = m.home_goals is not None and m.away_goals is not None
        cap = m.stage.league.goal_diff_cap
        m.result_label = result_text(m, cap, separator=SCORE_SEPARATOR) if has_result else ""
        m.result_rule = result_rule(m, cap)
        m.status_display = m.get_status_display()
        local = m.scheduled_start.astimezone(tz) if m.scheduled_start else None
        m.time_label = local.strftime("%H:%M") if local else "Unscheduled"
    submittable = [m for m in rows if m.is_submittable]
    clearances = KIND.clearances(submittable, today=today)
    # The pre-kick-off gate, per robot: the marker links to the match page's panel.
    for m in rows:
        m.home_block = m.away_block = None
        for side in ("home", "away"):
            clearance = clearances.get((m.pk, side))
            if clearance is None or clearance.mode is None or not clearance.cant_play:
                continue
            # Daily recording is today-only, so a future day can never be cleared ahead of time.
            if clearance.mode == "daily" and clearance.date > today:
                continue
            setattr(m, f"{side}_block", clearance)


def parse_match_filters(params, tz):
    """``(values, queryset lookups)`` for league / field / date; junk dates mean all dates.

    ``league`` and ``field`` may repeat (pick lists). ``league`` / ``field_id`` hold the one
    chosen value, or nothing when several or none are chosen.

    The first and last calendar days (``0001-01-01``, ``9999-12-31``) count as junk: in
    some timezones their day window, or its UTC conversion in the database layer,
    overflows ``datetime``.
    """
    leagues = [x for x in params.getlist("league") if x]
    field_ids = [int(x) for x in params.getlist("field") if x.isdecimal()]
    date = None
    with suppress(ValueError):
        date = datetime.date.fromisoformat(params.get("date") or "")
    if date in (datetime.date.min, datetime.date.max):
        date = None
    lookups = {}
    if date is not None:
        lookups["scheduled_start__gte"], lookups["scheduled_start__lt"] = day_bounds(date, tz)
    if leagues:
        lookups["stage__league__abbrev__in"] = leagues
    if field_ids:
        lookups["field_id__in"] = field_ids
    values = {
        "league": leagues[0] if len(leagues) == 1 else "",
        "leagues": leagues,
        "field_id": field_ids[0] if len(field_ids) == 1 else None,
        "field_ids": field_ids,
        "date": date,
    }
    return values, lookups


class DashboardJumpToMatchView(CapabilityRequiredMixin, View):
    """Match code -> its edit page; a miss goes back to ``next`` (else the grid) with a message.

    POST from the grid's jump field, GET from the top-bar box so it works without JS.
    """

    required_caps = Cap.RESULTS_ENTER
    capability_sport = Sport.SOCCER
    allow_when_archived = True  # a lookup-and-redirect; writes nothing

    def get(self, request, *args, **kwargs):
        return self._jump(request, request.GET)

    def post(self, request, *args, **kwargs):
        return self._jump(request, request.POST)

    def _jump(self, request, params):
        ref = (params.get("number") or params.get("code") or "").strip()
        match = find_match(self.tournament, ref) if ref else None
        if not ref:
            messages.error(request, "Enter a match number.")
        elif match is None or match.number is None:
            messages.error(request, f"There is no match {ref} in this tournament.")
        else:
            return redirect(self.url("soccer:match_edit", number=match.number))
        return redirect(safe_next_url(request) or self.url("soccer:results_entry"))


class MatchResultsEntryView(CapabilityRequiredMixin, View):
    """Every playable match in the filter, unscored ones highlighted and enterable inline.

    Scored rows stay listed (result and Edit link); rows with unresolved placeholders are inert.
    """

    required_caps = Cap.RESULTS_ENTER
    capability_sport = Sport.SOCCER

    def get(self, request, *args, **kwargs):
        tournament = self.tournament
        tz = tournament_tz(tournament)
        entry_leagues = leagues_for(request.user, tournament, Cap.RESULTS_ENTER)
        listed = Match.objects.filter(stage__league__in=entry_leagues, is_bye=False).exclude(
            status=Match.Status.CANCELLED
        )
        filters, lookups = parse_match_filters(request.GET, tz)
        # A display toggle, not a lookup: the counts ignore it.
        filters["unscored"] = request.GET.get("unscored") == "1"
        all_rows = list(
            listed.filter(**lookups)
            .select_related("home_team", "away_team", "field", "stage__league__tournament")
            .order_by("scheduled_start", "stage__order", "sequence", "pk")
        )
        annotate_entry_rows(tournament, all_rows, tz)
        if Cap.TEAMS_REACH_VIEW in self.staff.caps(None, Sport.SOCCER):
            attach_reach(t for m in all_rows for t in (m.home_team, m.away_team) if t is not None)
        # The counter and the empty text speak about the whole filter, not the toggle.
        total_count = len(all_rows)
        remaining_count = sum(1 for m in all_rows if m.is_submittable)
        rows = [m for m in all_rows if m.row_state != "scored"] if filters["unscored"] else all_rows

        next_match_day = None
        if not all_rows and filters["date"] is not None:
            earliest = (
                listed.filter(scheduled_start__isnull=False)
                .order_by("scheduled_start")
                .values_list("scheduled_start", flat=True)
                .first()
            )
            if earliest is not None:
                next_match_day = earliest.astimezone(tz).date()

        context = self.get_context_data(
            rows=rows,
            time_groups=self._time_groups(rows),
            total_count=total_count,
            remaining_count=remaining_count,
            leagues=entry_leagues.order_by("order", "name"),
            fields=sorted(tournament.fields.filter(group="soccer"), key=natural_name_key),
            filter_league=filters["league"],
            filter_field=filters["field_id"],
            filter_leagues=filters["leagues"],
            filter_field_ids=filters["field_ids"],
            filter_query=urlencode(
                [("league", x) for x in filters["leagues"]]
                + [("field", x) for x in filters["field_ids"]]
            ),
            league_pick=[
                (lg.abbrev, league_label(lg)) for lg in entry_leagues.order_by("order", "name")
            ],
            field_pick=[
                (v.pk, v.name)
                for v in sorted(tournament.fields.filter(group="soccer"), key=natural_name_key)
            ],
            filter_date=filters["date"].isoformat() if filters["date"] else "all",
            filter_unscored=filters["unscored"],
            show_all_query=self._show_all_query(request.GET),
            active_filters=bool(lookups) or filters["unscored"],
            effective_date=filters["date"],
            next_match_day=next_match_day,
            display_tz=tz,
            # The bar follows the League filter: a host looking at one league is never
            # offered another league's next round (W-1).
            todo_next=self._todo_next(
                entry_leagues.filter(abbrev__in=filters["leagues"])
                if filters["leagues"]
                else entry_leagues
            ),
        )
        return render(request, "soccer/match_results_entry.html", context)

    def _todo_next(self, entry_leagues):
        """What comes after scoring (next round, Advance), from the to-do engine (#386).

        Only the stage steps of the soccer leagues this user can schedule: no setup rows, no
        other leagues, nothing at all for a scorekeeper.
        """
        if self.tournament.is_archived:
            return None
        leagues = [
            league
            for league in entry_leagues
            if league.league_type == League.Type.SOCCER
            and Cap.SCHEDULE_EDIT in self.staff.caps(league)
        ]
        if not leagues:
            return None
        ctx = TodoContext.load(self.tournament, staff=self.staff, leagues=leagues, setup=False)
        grouped = {league: league_todo(league, ctx=ctx) for league in leagues}
        return tournament_next_step(grouped, self.staff, timezone.now(), skip=("enter_results",))

    @staticmethod
    def _show_all_query(params):
        """The current query string minus the unscored toggle."""
        kept = params.copy()
        kept.pop("unscored", None)
        return kept.urlencode()

    @staticmethod
    def _time_groups(rows):
        """Consecutive rows sharing a ``time_label`` (rows arrive ordered by start)."""
        return [
            {"label": label, "matches": list(group)}
            for label, group in groupby(rows, key=attrgetter("time_label"))
        ]


class MatchResultJSONView(MatchMixin, CapabilityRequiredMixin, View):
    """Per-row CAS endpoint completing a SCHEDULED match; other transitions stay on /edit/."""

    required_caps = Cap.RESULTS_ENTER
    capability_sport = Sport.SOCCER

    def capability_league(self):
        return self.get_match().stage.league

    def post(self, request, *args, **kwargs):
        match = self.get_match()
        try:
            return self._save(request, match)
        except Stale as exc:
            # The row keeps the typed score and links the newest version in a new tab.
            return JsonResponse(
                {
                    "ok": False,
                    "reason": "stale",
                    "message": str(exc),
                    "edit_url": self.edit_url(match),
                    "current": current_state(exc.obj),
                },
                status=409,
            )

    def _save(self, request, match):
        body = parse_json_body(request)
        if body is None:
            return invalid_response({"__all__": ["malformed body"]})
        errors = {}
        home, away, version, comment = parse_score_fields(body, errors)
        home_points, away_points = parse_optional_points(body, errors)
        if errors:
            return invalid_response(errors)
        check_token(match, version)
        # The grid offers Save on scheduled rows only, so another status means the row changed.
        if match.status != Match.Status.SCHEDULED:
            raise Stale(match)
        if not (match.home_team_id and match.away_team_id):
            return invalid_response({"__all__": ["match has unresolved placeholders"]})

        # Soft checks (#433): the client shows the messages and resends with ``confirm``.
        warnings = result_warnings(
            match.stage.league.scoring(), home, away, home_points, away_points
        )
        confirmed = parse_confirmed(body)
        if pending := unconfirmed(warnings, confirmed):
            return JsonResponse({"ok": False, "reason": "confirm", "warnings": pending}, status=409)

        # Informational only: a score is never refused for an inspection (a team that cannot
        # meet its conditions forfeits instead).
        blocks = KIND.block(match)
        payload = completion_payload(
            match,
            home,
            away,
            comment,
            request.user,
            home_points=home_points,
            away_points=away_points,
            device_submitted_at=parse_device_time(body.get("device_submitted_at")),
        )
        model_errors = shadow_validate_match_payload(match, payload)
        if model_errors:
            return invalid_response({f: list(msgs) for f, msgs in model_errors.items()})
        # The WHERE clause repeats the pre-checks so a row that changed under us
        # cannot be silently overwritten.
        if not commit_match_result_cas(
            match=match,
            payload=payload,
            submitted_version=version,
            actor=request.user,
            extra_filters=SCHEDULED_WITH_TEAMS,
            audit_extra=confirmation_audit([w["code"] for w in warnings]),
        ):
            raise Stale(Match.objects.get(pk=match.pk))
        unlocked = []
        propagation_failed = not resolve_downstream_placeholders_best_effort(
            match, actor=request.user, expected_feeder_version=match.version, unlocked=unlocked
        )
        auto_pair_next_round(match, actor=request.user)
        body = result_body(match, propagation_failed)
        body["unlocked"] = self._enterable_codes(request.user, unlocked)
        if blocks:
            body["inspection_warning"] = block_message(blocks)
        return JsonResponse(body)

    def _enterable_codes(self, user, codes):
        """The unlocked codes in leagues where ``user`` may enter results (others stay private)."""
        if not codes:
            return []
        allowed = set(
            Match.objects.filter(
                stage__league__in=leagues_for(user, self.tournament, Cap.RESULTS_ENTER),
                code__in=codes,
            ).values_list("code", flat=True)
        )
        return [c for c in codes if c in allowed]


class MatchEntryRowView(MatchMixin, CapabilityRequiredMixin, View):
    """GET: one match as the results-entry row, for the Ctrl+K popup.

    The row is enterable, scored or waiting, as on the results page. An archived
    tournament renders it read-only. 404 for an unknown code or another tournament's match.
    """

    required_caps = Cap.RESULTS_ENTER
    capability_sport = Sport.SOCCER
    match_select_related = ("stage__league__tournament", "home_team", "away_team", "field")

    def get_match(self):
        """The match for whatever was typed: a number, or an old stage-local code."""
        if not hasattr(self, "_match_cache"):
            match = find_match(
                self.tournament,
                self.kwargs["ref"],
                Match.objects.select_related(*self.match_select_related),
            )
            if match is None or match.number is None:
                raise Http404("No such match.")
            self._match_cache = match
        return self._match_cache

    def capability_league(self):
        return self.get_match().stage.league

    def get(self, request, *args, **kwargs):
        match = self.get_match()
        tz = tournament_tz(self.tournament)
        annotate_entry_rows(self.tournament, [match], tz)
        if self.tournament.is_archived and match.row_state == "enterable":
            match.row_state = "readonly"
            match.status_display = "Archived \u00b7 read-only"
        context = self.get_context_data(m=match, display_tz=tz, refapp_prefix="popup-refapp-")
        return render(request, "soccer/_match_entry_popup.html", context)
