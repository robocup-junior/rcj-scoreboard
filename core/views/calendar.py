"""The tournament calendar page and painting the hours of its columns.

The page is the calendar component (``core.calendar.component``) over the data of
``core.calendar.page``; this view adds Show by (``?by=location|people|team``) and the wizard's
Breaks panel.
"""

import json
import math
from urllib.parse import urlencode

from django.http import JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views import View
from django.views.generic import TemplateView

from core.calendar.component import app_page_context
from core.calendar.filters import parse
from core.calendar.page import build_calendar_data, team_view
from core.calendar.painting import PaintView, RefereeColumns, TableColumns
from core.mixins import CapabilityRequiredMixin
from core.models import UserPreference
from core.people.role_shortfalls import RoleShortfalls
from core.referees import calendar as rc
from core.roles import Cap, Sport
from core.setup import breaks as breaks_setup
from core.setup import wizard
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
        base,
        shortfalls,
        params,
        may_paint=may,
        per_url=reverse("tournament:calendar", kwargs=slug) + "?" + urlencode(query),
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
            return JsonResponse({"error": "Not JSON."}, status=400)
        if not isinstance(body, dict):
            return JsonResponse({"error": "Not an object."}, status=400)
        sides = {
            k: v
            for k, v in body.items()
            if k in ("w", "h") and isinstance(v, (int, float)) and not isinstance(v, bool)
        }
        if not all(math.isfinite(v) for v in sides.values()):
            return JsonResponse({"error": "Sizes are numbers of pixels."}, status=400)
        size = {k: max(200, min(int(v), 20000)) for k, v in sides.items()}
        key = GRID_SIZE_KEYS.get(request.GET.get("page", "calendar"))
        if key is None:
            return JsonResponse({"error": "Unknown page."}, status=400)
        identity = {"user": request.user, "tournament": self.tournament, "key": key}
        if size:
            UserPreference.objects.update_or_create(**identity, defaults={"value": size})
        else:
            UserPreference.objects.filter(**identity).delete()
        return JsonResponse({"ok": True, "size": size})


class CalendarPaintView(PaintView):
    """The tables' hours: the fields capability here, and per table ``may_write_field``."""

    required_caps = Cap.TOURNAMENT_FIELDS_MANAGE
    columns = TableColumns


class RefereePaintView(PaintView):
    """The referees' availability, in the columns of Show by People."""

    required_caps = Cap.REFEREES_MANAGE
    capability_sport = Sport.SOCCER
    columns = RefereeColumns


class RefereeCalendarView(CapabilityRequiredMixin, View):
    """The calendar shown by People at its own address, with the same filters (``mode``,
    ``league``, ``experience``, ``referee``, ``q``)."""

    required_caps = Cap.SCHEDULE_VIEW

    def get(self, request, *args, **kwargs):
        query = request.GET.copy()
        query["by"] = "people"
        return redirect(self.url("tournament:calendar") + "?" + query.urlencode())
