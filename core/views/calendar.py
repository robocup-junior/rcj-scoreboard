"""The tournament calendar page (#370, #553) and painting the locations' hours on it.

The page is the calendar component (``core.calendar.component``) over the data of
``core.calendar.page``; this view adds Show by (``?by=location|people|team``) and the wizard's
Breaks panel.
"""

import datetime
import json
import math
import zoneinfo
from urllib.parse import urlencode

from auditlog.models import LogEntry
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import ngettext, pgettext
from django.views import View
from django.views.generic import TemplateView

from core.activity.audit import created_changes, log_bulk
from core.calendar.availability import apply_day_windows, paint
from core.calendar.component import app_page_context
from core.calendar.filters import parse
from core.calendar.hours import TournamentHours, tournament_days
from core.calendar.page import build_calendar_data, team_view
from core.concurrency import token_matches
from core.forms.calendar import RESTORE, CalendarPaintForm
from core.mixins import CapabilityRequiredMixin, TournamentLockedPostMixin
from core.models import Field, UserPreference
from core.people.role_shortfalls import RoleShortfalls
from core.referees import calendar as rc
from core.roles import Cap, Sport
from core.setup import breaks as breaks_setup
from core.setup import wizard
from core.web.nav import safe_next_url
from core.web.saved_filters import preferences

#: Show by: the columns of the calendar.
SHOW_BY = ("location", "people", "team")


def show_by(tournament, staff, get) -> tuple[dict, dict, dict]:
    """``(data, list data, context)`` of the calendar for ``?by=`` in ``get``. Location is the
    page's own data; People (``core.referees.calendar``) and Team (``core.calendar.page``) show
    the same items in other columns, read only, while the list keeps the items once each."""
    by = get.get("by") if get.get("by") in SHOW_BY else "location"
    shortfalls = RoleShortfalls(tournament, staff)
    base = build_calendar_data(tournament, staff, shortfalls)
    extra = {"by": by}
    if by == "location":
        return base, base, extra
    if by == "team":
        data = team_view(base, parse(get))
        return _with_base(data, base), base, extra
    params = rc.params(tournament, get)
    query = [("by", "people"), ("mode", rc.MODE_PER)]
    query += [("league", pk) for pk in params["league_ids"]]
    if params["experience"] != "any":
        query.append(("experience", params["experience"]))
    slug = {"slug": tournament.slug}
    may = Cap.REFEREES_MANAGE in staff.caps(None, Sport.SOCCER) and not tournament.is_archived
    data = rc.build_data(
        tournament,
        staff,
        base=base,
        shortfalls=shortfalls,
        may_paint=may,
        per_url=reverse("tournament:calendar", kwargs=slug) + "?" + urlencode(query),
        **params,
    )
    data["urls"] = {
        **data["urls"],
        "paint": reverse("tournament:calendar_referees_paint", kwargs=slug),
    }
    extra.update(
        params=params,
        referee_groups=rc.referee_choices(tournament),
        referee_selected=params["only"] or [],
        league_choices=list(tournament.leagues.order_by("order", "abbrev")),
        experience_choices=rc.EXPERIENCE_CHOICES,
    )
    # The count view lists its blocks; per person, the list keeps each item once.
    data = _with_base(data, base)
    return data, data if params["mode"] == rc.MODE_COUNT else base, extra


def _with_base(data: dict, base: dict) -> dict:
    """The copies' real items, for the page's selection, list, tokens and filters, and the real
    locations (the match panel names a match's field while the columns are teams or people)."""
    return {
        **data,
        "base": {
            "matches": base["matches"] + base["unplaced"],
            "events": base["events"],
            "tables": base["tables"],
        },
    }


def clash_notices_html(tournament, staff) -> str:
    """The clash notices above the Calendar again (``{% clash_notices %}``), for the data
    refresh after a write: those of the leagues the caller may schedule."""
    from core.team_events.service import editable_leagues
    from soccer.templatetags.clash_notices import notices_html

    return notices_html(tournament, {league.pk for league in editable_leagues(staff, tournament)})


def may_write_field(staff, field, tournament) -> bool:
    """Whoever may change this table's times: hosts, or the fields capability in every league
    the table serves (a table with no league serves every league of its group). The Fields
    pages' rule."""
    if staff.everything:
        return True
    served = {league.pk for league in field.leagues.all()}
    leagues = [
        lg
        for lg in tournament.leagues.all()
        if (lg.pk in served if served else Field.group_for(lg) == field.group)
    ]
    return bool(leagues) and all(Cap.TOURNAMENT_FIELDS_MANAGE in staff.caps(lg) for lg in leagues)


class CalendarView(CapabilityRequiredMixin, TemplateView):
    """The tournament calendar (``calendar/app.html``): days by locations, calendar items, chip
    filters, drag and drop, blocks, selection and a list view. Anyone who may see a schedule
    somewhere; what they see is cut to their leagues. Hours are painted in the app."""

    required_caps = Cap.SCHEDULE_VIEW
    template_name = "calendar/app.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        in_wizard = wizard.on_step(self.request, self.tournament, "breaks")
        data, list_data, extra = show_by(self.tournament, self.staff, self.request.GET)
        ctx.update(
            app_page_context(
                self.tournament,
                self.staff,
                self.request.GET,
                self.request.get_full_path(),
                data=data,
                list_data=list_data,
                compact=in_wizard,
            ),
            **extra,
        )
        if in_wizard and Cap.TOURNAMENT_SETTINGS in self.staff.caps(None):
            ctx["breaks_lines"] = breaks_setup.lines(self.tournament)
        ctx["grid_size"] = grid_size(self.request, self.tournament)
        return ctx


#: The ``UserPreference`` key of the grid's size, per page: the calendar and Fields & rooms.
GRID_SIZE_KEYS = {"calendar": "calendar:grid", "venue": "locations:grid"}


def grid_size(request, tournament, page: str = "calendar") -> dict:
    """The grid's size this user dragged it to on ``page`` (a ``GRID_SIZE_KEYS`` key):
    ``{"w": px, "h": px}`` (either may be missing), or ``{}``. From the request's one read of
    the user's preferences (the sidebar shares it)."""
    if not request.user.is_authenticated:
        return {}
    value = preferences(request, tournament.slug).get(GRID_SIZE_KEYS[page])
    value = value if isinstance(value, dict) else {}
    return {k: v for k, v in value.items() if k in ("w", "h") and isinstance(v, int)}


class CalendarGridSizeView(CapabilityRequiredMixin, View):
    """POST ``{"w": px, "h": px}``: the size the grid was dragged to, kept for this user (a
    ``null`` side goes back to the default); ``?page=venue`` keeps the Fields & rooms page's
    own size. Personal, so not audited. An archived tournament refuses it like every POST
    (423): the size is then just not remembered."""

    required_caps = Cap.SCHEDULE_VIEW
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        try:
            body = json.loads(request.body or b"{}")
        except ValueError:
            return JsonResponse({"error": _("Not JSON.")}, status=400)
        if not isinstance(body, dict):
            return JsonResponse({"error": _("Not an object.")}, status=400)
        sides = {
            k: v
            for k, v in body.items()
            if k in ("w", "h") and isinstance(v, (int, float)) and not isinstance(v, bool)
        }
        if not all(math.isfinite(v) for v in sides.values()):
            return JsonResponse({"error": _("Sizes are numbers of pixels.")}, status=400)
        size = {k: max(200, min(int(v), 20000)) for k, v in sides.items()}
        key = GRID_SIZE_KEYS.get(request.GET.get("page", "calendar"))
        if key is None:
            return JsonResponse({"error": _("Unknown page.")}, status=400)
        identity = {"user": request.user, "tournament": self.tournament, "key": key}
        if size:
            UserPreference.objects.update_or_create(**identity, defaults={"value": size})
        else:
            UserPreference.objects.filter(**identity).delete()
        return JsonResponse({"ok": True, "size": size})


class _PaintWriter(View):
    """Apply one painted range to the hours of one or more tables (or put earlier hours back),
    row by row so the audit log gets every change, under the tournament lock.

    The page sends it with ``Accept: application/json`` and gets the message and an undo
    payload back; a plain form post redirects with a message."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        form = CalendarPaintForm(request.POST, tournament=self.tournament)
        back = safe_next_url(request) or reverse(
            "tournament:calendar", kwargs={"slug": self.tournament.slug}
        )
        wants_json = "application/json" in request.headers.get("Accept", "")  # not translated
        if not form.is_valid():
            errors = [f"{name}: {e}" for name, errs in form.errors.items() for e in errs]
            return self._refuse(request, back, errors, 400, wants_json)
        data = form.cleaned_data
        fields = list(
            Field.objects.filter(tournament=self.tournament, pk__in=data["fields"])
            .prefetch_related("leagues")
            .order_by("name")
        )
        if len(fields) != len(data["fields"]):
            raise Http404
        for field in fields:
            if not may_write_field(self.staff, field, self.tournament):
                raise PermissionDenied(_("You may not change this field's times."))
        hours = TournamentHours(self.tournament, fields)
        stale = [
            f.name
            for f in fields
            if not token_matches(hours.digest(f), data["digests"].get(str(f.pk)))
        ]
        if stale:
            return self._refuse(
                request,
                back,
                [
                    _(
                        "The hours of %(fields)s changed since you loaded the page. "
                        "Nothing was saved."
                    )
                    % {"fields": ", ".join(stale)}
                ],
                409,
                wants_json,
            )
        days = [] if data["mode"] == RESTORE else data["dates"]
        before = {f.pk: {day: self._decided_windows(hours, f, day) for day in days} for f in fields}
        if data["mode"] == RESTORE:
            self._restore(fields, data["snapshot"])
            message = _("Put the earlier hours back.")
        else:
            # A day that is not decided yet is marked and gets the default hours as rows first,
            # so the painted change is applied to what the table showed (one audit batch).
            self._seed(fields, data["dates"], hours, request.user)
            for field in fields:
                self._paint(field, data)
            message = self._message(fields, data)
        after = TournamentHours(self.tournament, fields)
        after_digests = {f.pk: after.digest(f) for f in fields}
        stranded = sum(self._stranded(f) for f in fields) if data["mode"] == "unavailable" else 0
        if wants_json:
            undo = None
            if data["mode"] != RESTORE:
                # The hours as they were on every painted day (an empty list: no hours then).
                snapshot = {
                    str(f.pk): {
                        day.isoformat(): None
                        if spans is None
                        else [[a.strftime("%H:%M:%S"), b.strftime("%H:%M:%S")] for a, b in spans]
                        for day, spans in before[f.pk].items()
                    }
                    for f in fields
                }
                undo = {
                    "mode": RESTORE,
                    "fields": [f.pk for f in fields],
                    "digests": json.dumps({str(k): v for k, v in after_digests.items()}),
                    "snapshot": json.dumps(snapshot),
                }
            return JsonResponse(
                {
                    "ok": True,
                    "message": message,
                    "stranded": stranded,
                    "stranded_from": self._stranded_from(fields) if stranded else {},
                    "undo": undo,
                    "digests": {str(k): v for k, v in after_digests.items()},
                }
            )
        messages.success(request, message)
        if stranded:
            messages.warning(
                request,
                ngettext(
                    "%(n)s match or run now sit outside the Hours of their field. They stay where "
                    "they are; move them or add the time back.",
                    "%(n)s matches or runs now sit outside the Hours of their field. They stay "
                    "where they are; move them or add the time back.",
                    stranded,
                )
                % {"n": stranded},
            )
        return redirect(back)

    @staticmethod
    def _decided_windows(hours, field, day):
        """The stored hours of a decided day, or ``None`` for a day that follows the default."""
        return hours.windows(field, day) if hours.decided(field, day) else None

    def _seed(self, fields, dates, hours, actor):
        """Mark every day to be painted and give a not yet decided one the default hours as rows.
        A day decided by its rows alone is marked too, so painting away its last hour leaves it
        closed instead of falling back to the default."""
        from soccer.models import FieldAvailability, FieldHoursDay

        rows = []
        for field in fields:
            for day in dates:
                FieldHoursDay.objects.get_or_create(field=field, date=day)
                if hours.decided(field, day):
                    continue
                rows += [
                    FieldAvailability(field=field, date=day, starts_at=start, ends_at=end)
                    for start, end in hours.default(field, day)
                ]
        created = FieldAvailability.objects.bulk_create(rows)
        log_bulk(created, action=LogEntry.Action.CREATE, actor=actor, changes_for=created_changes)

    def _paint(self, field, data):
        from soccer.models import FieldAvailability

        rows = list(FieldAvailability.objects.filter(field=field))
        for day in data["dates"]:
            day_rows = [row for row in rows if row.date == day]
            new = paint(
                [(row.starts_at, row.ends_at) for row in day_rows],
                start=data["start"],
                end=data["end"],
                mode=data["mode"],
            )
            apply_day_windows(field, day, day_rows, new, model=FieldAvailability)

    def _restore(self, fields, snapshot):
        from soccer.models import FieldAvailability, FieldHoursDay

        for field in fields:
            rows = list(FieldAvailability.objects.filter(field=field))
            for day, spans in snapshot.get(str(field.pk), {}).items():
                day_rows = [row for row in rows if row.date == day]
                if spans is None:  # the day followed the default before: it does again
                    apply_day_windows(field, day, day_rows, [], model=FieldAvailability)
                    for mark in FieldHoursDay.objects.filter(field=field, date=day):
                        mark.delete()
                    continue
                FieldHoursDay.objects.get_or_create(field=field, date=day)
                apply_day_windows(field, day, day_rows, list(spans), model=FieldAvailability)

    def _message(self, fields, data) -> str:
        """ "Table 3, Table 4: closed 12:00-13:00 on Sat" (the undo toast's text)."""
        is_open = data["mode"] == "available"
        every = {d.isoformat() for d in data["dates"]} >= set(
            (self.tournament.start_date + datetime.timedelta(days=n)).isoformat()
            for n in range((self.tournament.end_date - self.tournament.start_date).days + 1)
        )
        if every and len(data["dates"]) > 1:
            text = (
                _("%(fields)s: open %(hours)s every day")
                if is_open
                else _("%(fields)s: closed %(hours)s every day")
            )
        else:
            text = (
                _("%(fields)s: open %(hours)s on %(days)s")
                if is_open
                else _("%(fields)s: closed %(hours)s on %(days)s")
            )
        weekday = pgettext("date format", "D")
        return text % {
            "fields": ", ".join(f.name for f in fields),
            "hours": f"{data['start']:%H:%M}\u2013{data['end']:%H:%M}",
            "days": ", ".join(date_format(d, weekday) for d in data["dates"]),
        }

    def _stranded_from(self, fields) -> dict:
        """``{table id: {"count", "since"}}``: where the matches that no longer fit begin (local ISO
        time), so the page can offer to move them to another table (P-C12)."""
        out = {}
        for field in fields:
            rows = self._stranded_matches(field)
            if rows:
                tz = zoneinfo.ZoneInfo(self.tournament.timezone)
                first = min(m.scheduled_start for m in rows).astimezone(tz)
                out[str(field.pk)] = {"count": len(rows), "since": first.strftime("%Y-%m-%dT%H:%M")}
        return out

    def _stranded(self, field) -> int:
        """Scheduled matches and runs on the location that no longer fit one of its windows."""
        from core.calendar.busy import holds

        windows = self._windows(field)
        runs = [
            hold
            for hold in holds(self.tournament, location_ids=[field.pk])
            if hold.kind == "run"
            and not any(ws <= hold.start and hold.end <= we for ws, we in windows)
        ]
        return len(self._stranded_matches(field, windows)) + len(runs)

    def _windows(self, field) -> list:
        import datetime as dt
        import zoneinfo

        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        hours = TournamentHours(self.tournament, [field])
        days = {*tournament_days(self.tournament)} | hours.decided_days(field)
        return [
            (dt.datetime.combine(day, a, tzinfo=tz), dt.datetime.combine(day, b, tzinfo=tz))
            for day in days
            for a, b in hours.windows(field, day)
        ]

    def _stranded_matches(self, field, windows=None) -> list:
        """Scheduled matches on the table that no longer fit one of its windows."""
        from soccer.models import Match
        from soccer.schedule.timing import effective_match_duration

        windows = self._windows(field) if windows is None else windows
        matches = Match.objects.filter(
            field=field, scheduled_start__isnull=False, status=Match.Status.SCHEDULED
        ).select_related(
            "stage__league__tournament__schedule_template", "stage__league__schedule_overrides"
        )
        out = []
        for match in matches:
            end = match.scheduled_start + effective_match_duration(match)
            if not any(ws <= match.scheduled_start and end <= we for ws, we in windows):
                out.append(match)
        return out

    def _refuse(self, request, back, errors, status, wants_json=False):
        if wants_json:
            return JsonResponse(
                {"ok": False, "errors": errors, "stale": status == 409}, status=status
            )
        return render(
            request,
            "calendar/paint_refused.html",
            {"errors": errors, "back": back, "tournament": self.tournament, "stale": status == 409},
            status=status,
        )


class CalendarPaintView(TournamentLockedPostMixin, CapabilityRequiredMixin, _PaintWriter):
    """POST only. The fields capability, and per table the Fields pages' rule."""

    required_caps = Cap.TOURNAMENT_FIELDS_MANAGE
