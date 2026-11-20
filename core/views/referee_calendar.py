"""Calendar -> Referees (P-C9, REF-1 b): the one calendar component with a column per referee, a
"how many are available" view, and the paint endpoint that writes ``RefereeAvailability``."""

from __future__ import annotations

import datetime
import json
import zoneinfo
from urllib.parse import urlencode

from django.http import Http404, JsonResponse
from django.views import View
from django.views.generic import TemplateView

from core import referee_calendar as rc
from core.archive import lock_tournament
from core.availability import AVAILABLE, UNAVAILABLE
from core.calendar_component import app_page_context, list_html
from core.forms.calendar import RESTORE, CalendarPaintForm
from core.mixins import CapabilityRequiredMixin, archived_response
from core.roles import Cap, Sport


def _clock(minutes: int) -> str:
    """Minutes of a day as the form's time text (the end of the day is 23:59:59)."""
    return "23:59:59" if minutes >= 1440 else f"{minutes // 60:02d}:{minutes % 60:02d}:00"


def _minutes(value: datetime.time) -> int:
    if (value.hour, value.minute, value.second) == (23, 59, 59):
        return 1440
    return value.hour * 60 + value.minute


def _may_manage(staff) -> bool:
    return Cap.REFEREES_MANAGE in staff.caps(None, Sport.SOCCER)


class RefereeCalendarView(CapabilityRequiredMixin, TemplateView):
    """The calendar with referees as columns. ``?mode=count`` is the count view; filters:
    ``league`` (several: a pick list of leagues), ``experience`` (any, experienced, very) and
    ``referee`` (several: a pick list of referees grouped by league, so ``?referee=`` presets it to
    that referee's column; ``q``, a name search, still works in a link)."""

    required_caps = Cap.SCHEDULE_VIEW
    template_name = "calendar/referees.html"

    def params(self) -> dict:
        get = self.request.GET
        leagues = {lg.pk for lg in self.tournament.leagues.all()}
        return {
            "mode": rc.MODE_COUNT if get.get("mode") == rc.MODE_COUNT else rc.MODE_PER,
            "league_ids": [
                int(v) for v in get.getlist("league") if v.isdigit() and int(v) in leagues
            ],
            "experience": get.get("experience")
            if get.get("experience") in ("experienced", "very")
            else "any",
            "q": get.get("q", "").strip(),
            "only": [int(v) for v in get.getlist("referee") if v.isdigit()] or None,
        }

    def per_url(self, params) -> str:
        """The Per referee page with the filters of this page, for a count block's link."""
        query = [("mode", rc.MODE_PER)]
        query += [("league", pk) for pk in params["league_ids"]]
        if params["experience"] != "any":
            query.append(("experience", params["experience"]))
        return self.url("tournament:calendar_referees") + "?" + urlencode(query)

    def render_to_response(self, context, **response_kwargs):
        if "application/json" in self.request.headers.get("Accept", ""):
            return JsonResponse(
                {**context["data"], "list_html": list_html(context, self.request)},
                **response_kwargs,
            )
        return super().render_to_response(context, **response_kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        params = self.params()
        may = _may_manage(self.staff) and not self.tournament.is_archived
        data = rc.build_data(
            self.tournament, self.staff, may_paint=may, per_url=self.per_url(params), **params
        )
        data["urls"] = {
            **data["urls"],
            "data": self.request.get_full_path(),
            "paint": self.url("tournament:calendar_referees_paint"),
        }
        get = self.request.GET.copy()
        if "day" not in get:
            get["day"] = "tour" if params["mode"] == rc.MODE_COUNT else get.get("day", "tour")
        ctx.update(
            app_page_context(
                self.tournament, self.staff, get, self.request.get_full_path(), data=data
            )
        )
        ctx.update(
            params=params,
            referee_groups=rc.referee_choices(self.tournament),
            referee_selected=params["only"] or [],
            league_choices=list(self.tournament.leagues.order_by("order", "abbrev")),
            experience_choices=rc.EXPERIENCE_CHOICES,
            referee_count=len(data["tables"]) if params["mode"] == rc.MODE_PER else None,
            list_url=self.url("tournament:referee_list"),
        )
        return ctx


class RefereePaintView(CapabilityRequiredMixin, View):
    """POST only: paint a range available (green) or not available (red) in referee columns, or
    put earlier hours back. Same contract as the tables' paint endpoint, so the calendar sends
    the same request. Painting not available over an assigned shift answers 409 with the shifts;
    the page asks, then sends ``unassign=1`` (take them off the match) or ``keep=1`` (keep them,
    flagged)."""

    http_method_names = ["post", "options"]
    required_caps = Cap.REFEREES_MANAGE
    capability_sport = Sport.SOCCER

    def post(self, request, *args, **kwargs):
        from soccer.models import MatchReferee, Referee

        if self.tournament.is_archived:
            return archived_response(request, self.tournament)
        form = CalendarPaintForm(request.POST, tournament=self.tournament)
        if not form.is_valid():
            errors = [f"{n}: {e}" for n, errs in form.errors.items() for e in errs]
            return JsonResponse({"ok": False, "errors": errors}, status=400)
        data = form.cleaned_data
        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        referees = list(
            Referee.objects.filter(tournament=self.tournament, pk__in=data["fields"])
            .select_related("person")
            .prefetch_related("availability")
            .order_by("person__last_name", "person__first_name")
        )
        if len(referees) != len(set(data["fields"])):
            raise Http404
        stale = [rc.rname(r) for r in referees if rc.digest(r) != data["digests"].get(str(r.pk))]
        if stale:
            return JsonResponse(
                {
                    "ok": False,
                    "errors": [
                        f"The hours of {', '.join(stale)} changed since you loaded the page. Nothing was saved."
                    ],
                },
                status=409,
            )
        mode = data["mode"]
        start = end = None
        if mode != RESTORE:
            start = data["start"].hour * 60 + data["start"].minute
            end = data["end"].hour * 60 + data["end"].minute
        clashes = []
        if mode == UNAVAILABLE:
            clashes = self._assigned(referees, data["dates"], start, end, tz)
            if clashes and not (request.POST.get("unassign") or request.POST.get("keep")):
                return JsonResponse(
                    {
                        "ok": False,
                        "assigned": [
                            {
                                "referee": rc.rname(c["referee"]),
                                "code": c["code"],
                                "start": c["when"],
                            }
                            for c in clashes
                        ],
                        "errors": [
                            f"{rc.rname(c['referee'])} is assigned to {c['code']} at {c['when']}."
                            for c in clashes
                        ],
                    },
                    status=409,
                )
        from django.db import transaction

        with transaction.atomic():
            lock_tournament(self.tournament.pk)
            before = {r.pk: self._by_day(r, tz) for r in referees}
            if mode == RESTORE:
                for r in referees:
                    for day, spans in data["snapshot"].get(str(r.pk), {}).items():
                        rc.write_day(r, day, [(_minutes(a), _minutes(b)) for a, b in spans], tz)
                message = "Put the earlier hours back."
            else:
                for r in referees:
                    for day in data["dates"]:
                        current = rc.day_windows(r.availability.all(), day, tz)
                        rc.write_day(r, day, rc.paint_day(current, start, end, mode), tz)
                message = self._message(referees, data, mode)
            if request.POST.get("unassign") and clashes:
                MatchReferee.objects.filter(pk__in=[c["pk"] for c in clashes]).delete()
        fresh = {
            r.pk: r
            for r in Referee.objects.filter(pk__in=[r.pk for r in referees]).prefetch_related(
                "availability"
            )
        }
        digests = {str(pk): rc.digest(r) for pk, r in fresh.items()}
        undo = None
        if mode != RESTORE:
            days = sorted({d.isoformat() for d in data["dates"]})
            undo = {
                "mode": RESTORE,
                "fields": [r.pk for r in referees],
                "digests": json.dumps(digests),
                "snapshot": json.dumps(
                    {
                        str(r.pk): {
                            day: [[_clock(a), _clock(b)] for a, b in before[r.pk].get(day, [])]
                            for day in days
                        }
                        for r in referees
                    }
                ),
            }
        kept = len(clashes) if request.POST.get("keep") else 0
        return JsonResponse(
            {"ok": True, "message": message, "stranded": kept, "undo": undo, "digests": digests}
        )

    @staticmethod
    def _by_day(referee, tz):
        out = {}
        for row in referee.availability.all():
            day = row.starts_at.astimezone(tz).date()
            while day <= row.ends_at.astimezone(tz).date():
                w = rc.clip(row, day, tz)
                if w:
                    out.setdefault(day.isoformat(), []).append(w)
                day += datetime.timedelta(days=1)
        return {d: rc.merge(ws) for d, ws in out.items()}

    def _assigned(self, referees, dates, start, end, tz):
        from soccer.models import MatchReferee
        from soccer.scheduling import effective_match_duration

        out = []
        for row in MatchReferee.objects.filter(
            referee__in=referees, match__scheduled_start__isnull=False
        ).select_related(
            "match__stage__league__tournament__schedule_template",
            "match__stage__league__schedule_overrides",
            "referee",
        ):
            m = row.match
            local = m.scheduled_start.astimezone(tz)
            if local.date() not in dates:
                continue
            s = local.hour * 60 + local.minute
            e = s + int(effective_match_duration(m).total_seconds() // 60)
            if s < end and start < e:
                out.append(
                    {"pk": row.pk, "referee": row.referee, "code": m.code, "when": f"{local:%H:%M}"}
                )
        return out

    def _message(self, referees, data, mode) -> str:
        names = ", ".join(rc.rname(r) for r in referees)
        verb = "available" if mode == AVAILABLE else "not available"
        days = ", ".join(f"{d:%a}" for d in data["dates"])
        return f"{names}: {verb} {data['start']:%H:%M}\u2013{data['end']:%H:%M} on {days}"
