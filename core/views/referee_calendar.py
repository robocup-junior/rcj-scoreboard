"""Calendar -> Referees (P-C9, REF-1 b): the calendar's Show by People (``?by=people``) took
its place; the old address redirects there. The paint endpoint here writes
``PersonAvailability`` for the referee columns of that view."""

from __future__ import annotations

import datetime
import json
import zoneinfo

from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views import View

from core.archive import locks_tournament
from core.calendar.availability import AVAILABLE, UNAVAILABLE
from core.concurrency import snapshot_token, token_matches
from core.forms.calendar import RESTORE, CalendarPaintForm
from core.mixins import CapabilityRequiredMixin
from core.referees import calendar as rc
from core.roles import Cap, Sport


def _clock(minutes: int) -> str:
    """Minutes of a day as the form's time text (the end of the day is 23:59:59)."""
    return "23:59:59" if minutes >= 1440 else f"{minutes // 60:02d}:{minutes % 60:02d}:00"


def _minutes(value: datetime.time) -> int:
    if (value.hour, value.minute, value.second) == (23, 59, 59):
        return 1440
    return value.hour * 60 + value.minute


class RefereeCalendarView(CapabilityRequiredMixin, View):
    """The old referee calendar address: the calendar shown by People, with the same filters
    (``mode``, ``league``, ``experience``, ``referee``, ``q``)."""

    required_caps = Cap.SCHEDULE_VIEW

    def get(self, request, *args, **kwargs):
        query = request.GET.copy()
        query["by"] = "people"
        return redirect(self.url("tournament:calendar") + "?" + query.urlencode())


class RefereePaintView(CapabilityRequiredMixin, View):
    """POST only: paint a range available (green) or not available (red) in referee columns, or
    put earlier hours back. Same contract as the tables' paint endpoint, so the calendar sends
    the same request. Painting not available over an assigned shift answers 409 with the shifts;
    the page asks, then sends ``unassign=1`` (take them off the match) or ``keep=1`` (keep them,
    flagged)."""

    http_method_names = ["post", "options"]
    required_caps = Cap.REFEREES_MANAGE
    capability_sport = Sport.SOCCER

    @locks_tournament
    def post(self, request, *args, **kwargs):
        from soccer.models import MatchReferee, Referee

        form = CalendarPaintForm(request.POST, tournament=self.tournament)
        if not form.is_valid():
            errors = [f"{n}: {e}" for n, errs in form.errors.items() for e in errs]
            return JsonResponse({"ok": False, "errors": errors}, status=400)
        data = form.cleaned_data
        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        referees = self._referees(data["fields"])
        if len(referees) != len(set(data["fields"])):
            raise Http404
        # Read both the hours and any shifts to unassign under the same tournament lock.
        refused = self._refuse_stale(referees, data["digests"])
        if refused:
            return refused
        mode = data["mode"]
        start = end = None
        if mode != RESTORE:
            start = data["start"].hour * 60 + data["start"].minute
            end = data["end"].hour * 60 + data["end"].minute
        clashes = []
        if mode == UNAVAILABLE:
            clashes = self._assigned(referees, data["dates"], start, end, tz)
            assignments = snapshot_token(
                self.tournament, sorted((c["pk"], c["referee"].pk, c["start"]) for c in clashes)
            )
            if (
                clashes
                and not request.POST.get("keep")
                and not token_matches(assignments, request.POST.get("unassign"))
            ):
                return JsonResponse(
                    {
                        "ok": False,
                        "assignment_token": assignments,
                        "assigned": [
                            {
                                "referee": rc.rname(c["referee"]),
                                "code": c["code"],
                                "start": c["when"],
                            }
                            for c in clashes
                        ],
                        "errors": [
                            _("%(referee)s is assigned to %(match)s at %(time)s.")
                            % {
                                "referee": rc.rname(c["referee"]),
                                "match": c["code"],
                                "time": c["when"],
                            }
                            for c in clashes
                        ],
                    },
                    status=409,
                )
        before = {r.pk: self._by_day(r, tz) for r in referees}
        if mode == RESTORE:
            for r in referees:
                for day, spans in data["snapshot"].get(str(r.pk), {}).items():
                    rc.write_day(r, day, [(_minutes(a), _minutes(b)) for a, b in spans], tz)
            message = _("Put the earlier hours back.")
        else:
            for r in referees:
                for day in data["dates"]:
                    current = rc.day_windows(r.person.availability.all(), day, tz)
                    rc.write_day(r, day, rc.paint_day(current, start, end, mode), tz)
            message = self._message(referees, data, mode)
        if clashes and not request.POST.get("keep"):
            MatchReferee.objects.filter(pk__in=[c["pk"] for c in clashes]).delete()
        fresh = {
            r.pk: r
            for r in Referee.objects.filter(pk__in=[r.pk for r in referees])
            .select_related("person")
            .prefetch_related("person__availability")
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

    def _referees(self, pks):
        from soccer.models import Referee

        return list(
            Referee.objects.filter(tournament=self.tournament, pk__in=pks)
            .select_related("person")
            .prefetch_related("person__availability")
            .order_by("person__last_name", "person__first_name")
        )

    @staticmethod
    def _refuse_stale(referees, digests):
        """409 when a referee's hours are not the ones the page showed; None when they are."""
        stale = [r for r in referees if not token_matches(rc.digest(r), digests.get(str(r.pk)))]
        if not stale:
            return None
        names = ", ".join(rc.rname(r) for r in stale)
        return JsonResponse(
            {
                "ok": False,
                "stale": True,
                "errors": [
                    ngettext(
                        "The hours of %(names)s changed since you loaded the page. "
                        "Nothing was saved.",
                        "The hours of %(names)s changed since you loaded the page. "
                        "Nothing was saved.",
                        len(stale),
                    )
                    % {"names": names}
                ],
            },
            status=409,
        )

    @staticmethod
    def _by_day(referee, tz):
        out = {}
        for row in referee.person.availability.all():
            day = row.starts_at.astimezone(tz).date()
            while day <= row.ends_at.astimezone(tz).date():
                w = rc.clip(row, day, tz)
                if w:
                    out.setdefault(day.isoformat(), []).append(w)
                day += datetime.timedelta(days=1)
        return {d: rc.merge(ws) for d, ws in out.items()}

    def _assigned(self, referees, dates, start, end, tz):
        from soccer.models import MatchReferee
        from soccer.schedule.timing import effective_match_duration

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
                    {
                        "pk": row.pk,
                        "referee": row.referee,
                        "code": m.code,
                        "when": f"{local:%H:%M %Z}",
                        "start": local,
                    }
                )
        return out

    def _message(self, referees, data, mode) -> str:
        text = (
            _("%(names)s: available %(hours)s on %(days)s")
            if mode == AVAILABLE
            else _("%(names)s: not available %(hours)s on %(days)s")
        )
        return text % {
            "names": ", ".join(rc.rname(r) for r in referees),
            "hours": f"{data['start']:%H:%M}\u2013{data['end']:%H:%M}",
            "days": ", ".join(date_format(d, "D") for d in data["dates"]),
        }
