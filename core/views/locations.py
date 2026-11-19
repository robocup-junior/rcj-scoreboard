"""The Fields & rooms page (``fields/``): every location of the tournament on the calendar.

The calendar shows the locations as columns and only the venue-wide calendar items (ceremonies,
lunch, avoid and try-to-avoid blocks); no matches, runs or team items
(``core.calendar_page.venue_only``). A click on a column header opens that location's panel
(name, type, leagues, hours, Save / Cancel / Delete); "+ Add fields" opens the same panel to add
several numbered fields or rooms at once. ``?sport=soccer|rescue|rooms`` is the Show filter; a
sport's sidebar entry opens the page with it.

Reading needs ``schedule.view`` (the calendar's own gate). A write is per location:
``may_edit_location``. Every POST is one form of the panel (``action`` = ``save``, ``add`` or
``delete``) and runs under the tournament lock. A refused save or add shows the page again with
the panel open on what was typed.
"""

from __future__ import annotations

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.http import HttpResponseBadRequest, QueryDict
from django.shortcuts import get_object_or_404, redirect
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.views import View
from django.views.generic import TemplateView

from core import field_types
from core.archive_views import TournamentLockedPostMixin
from core.calendar_component import app_page_context
from core.calendar_page import build_calendar_data, venue_only
from core.field_setup import DEFAULT_PREFIX, MAX_BULK, NamesError, add_fields
from core.forms.field import ANY_LEAGUE, LISTED_LEAGUES, FieldForm
from core.hours import TournamentHours
from core.mixins import CapabilityRequiredMixin
from core.models import Field, League
from core.roles import Cap
from core.views.calendar import may_write_field

#: The Show filter (``?sport=``): every location, or one group. "rooms" also shows the other
#: locations (a stage, a hall).
SHOW_GROUPS = {
    "soccer": (Field.Group.SOCCER,),
    "rescue": (Field.Group.RESCUE,),
    "rooms": (Field.Group.ROOM, Field.Group.OTHER),
}
#: What "+ Add fields" may add, with the name start it suggests.
ADD_GROUPS = (
    (Field.Group.SOCCER, "Soccer field", DEFAULT_PREFIX),
    (Field.Group.RESCUE, "Rescue field", "Line"),
    (Field.Group.ROOM, "Room", "Interview room"),
)
#: The query keys a POST carries back to the page (its filters).
_KEPT = ("sport", "day")
#: How many users of a location the delete refusal names before "and N more".
_NAMED = 5


def _controls(staff, league) -> bool:
    """Whether the caller may change the fields of ``league``: the fields capability, or for a
    rescue league its committee (``league.configure``, the old rescue Fields page's rule)."""
    caps = staff.caps(league)
    if Cap.TOURNAMENT_FIELDS_MANAGE in caps:
        return True
    return league.league_type == League.Type.RESCUE and Cap.LEAGUE_CONFIGURE in caps


def may_edit_location(staff, field, tournament) -> bool:
    """Who may rename, retype, re-league or delete ``field``: whoever may set its hours
    (``may_write_field``), and for a rescue field the rescue committee in every league it serves
    (a field listing no league serves every rescue league). Rooms and other locations: hosts."""
    if may_write_field(staff, field, tournament):
        return True
    if field.group != Field.Group.RESCUE:
        return False
    served = {lg.pk for lg in field.leagues.all()}
    leagues = [
        lg
        for lg in tournament.leagues.all()
        if (lg.pk in served if served else lg.league_type == League.Type.RESCUE)
    ]
    return bool(leagues) and all(_controls(staff, lg) for lg in leagues)


def _span(windows) -> str:
    return ", ".join(f"{a:%H:%M}\u2013{b:%H:%M}" for a, b in windows) or "closed"


def hours_note(hours: TournamentHours, field, tournament) -> str:
    """Where the location's hours come from: painted on the calendar, its leagues', or the
    tournament's (``core.hours``: a day nobody painted follows the default)."""
    painted = len(hours.decided_days(field))
    if painted:
        return f"Painted on the calendar for {painted} day{pluralize(painted)}."
    source = "its leagues" if hours.league_ids(field) else "the tournament"
    return f"From {source}: {_span(hours.default(field, tournament.start_date))}"


def uses_of(field) -> list[str]:
    """What still uses ``field``: "4 matches (A1, A2, ...)", "1 calendar item (Lunch)"."""
    from rescue.models import RescueRun
    from soccer.models import Match

    out = []
    groups = (
        ("match", "matches", [m.code for m in Match.objects.filter(field=field).order_by("code")]),
        (
            "run",
            "runs",
            [
                r.team.name if r.team_id else "an open run"
                for r in RescueRun.objects.filter(field=field).select_related("team")
            ],
        ),
        ("calendar item", "calendar items", [e.name for e in field.team_events.order_by("name")]),
    )
    for one, many, names in groups:
        if not names:
            continue
        shown = ", ".join(names[:_NAMED])
        if len(names) > _NAMED:
            shown += f" and {len(names) - _NAMED} more"
        out.append(f"{len(names)} {one if len(names) == 1 else many} ({shown})")
    return out


class LocationsView(TournamentLockedPostMixin, CapabilityRequiredMixin, TemplateView):
    """``fields/``: the Fields & rooms page and its panel's POSTs."""

    required_caps = Cap.SCHEDULE_VIEW
    template_name = "locations/page.html"

    # --- reading -------------------------------------------------------------------------

    def show(self) -> str:
        value = self.request.GET.get("sport", "")
        return value if value in SHOW_GROUPS else ""

    def page_url(self, query: QueryDict | dict | None = None) -> str:
        url = reverse("tournament:locations", kwargs={"slug": self.tournament.slug})
        kept = QueryDict(mutable=True)
        for key in _KEPT:
            value = (query or {}).get(key)
            if value:
                kept[key] = value
        return f"{url}?{kept.urlencode()}" if kept else url

    def writable_leagues(self, group=None) -> list[League] | None:
        """The leagues (of ``group``) the caller may put a field in; ``None``: any (a host)."""
        if self.staff.everything:
            return None
        return [
            lg
            for lg in self.tournament.leagues.order_by("order", "name")
            if (group is None or Field.group_for(lg) == group) and _controls(self.staff, lg)
        ]

    def add_groups(self) -> list[dict]:
        """The groups the caller may add locations to: a field group needs control of one of
        its leagues (a host: always); rooms, like their edits (``may_edit_location``), hosts."""
        out = []
        for group, label, prefix in ADD_GROUPS:
            if group == Field.Group.ROOM:
                allowed = self.staff.everything
            else:
                writable = self.writable_leagues(group)
                allowed = writable is None or bool(writable)
            if allowed:
                out.append({"group": group, "label": label, "prefix": prefix})
        return out

    def get_context_data(self, panel=None, **kwargs):
        ctx = super().get_context_data(**kwargs)
        data = venue_only(build_calendar_data(self.tournament, self.staff))
        page = app_page_context(
            self.tournament, self.staff, self.request.GET, self.request.get_full_path(), data=data
        )
        show = self.show()
        page["view"] = page["page_state"]["view"] = "calendar"
        page["page_state"]["show"] = show
        shown = {t["id"] for t in data["tables"]}
        fields = [
            f for f in Field.for_items(self.tournament).prefetch_related("leagues") if f.pk in shown
        ]
        field_types.attach_labels(fields)
        hours = TournamentHours(self.tournament, fields)
        locked = self.tournament.is_archived
        locations = [
            {
                "id": f.pk,
                "name": f.name,
                "short": f.short_name,
                "group": f.group,
                "groupLabel": f.get_group_display(),
                "type": f.table_type,
                "leagues": [lg.pk for lg in f.leagues.all()],
                "test": f.is_test,
                "feature": f.feature_table,
                "hours": hours_note(hours, f, self.tournament),
                "writable": not locked and may_edit_location(self.staff, f, self.tournament),
            }
            for f in fields
        ]
        leagues = list(self.tournament.leagues.order_by("order", "name"))
        offered = {}
        for group in Field.TYPED_GROUPS:
            writable = self.writable_leagues(group)
            mine = [lg for lg in leagues if Field.group_for(lg) == group]
            offered[group] = [(lg.pk, f"{lg.name} ({lg.abbrev})") for lg in mine]
            offered[f"{group}_writable"] = (
                [lg.pk for lg in mine] if writable is None else [lg.pk for lg in writable]
            )
        ctx.update(page)
        ctx.update(
            venue=True,
            show=show,
            show_choices=[
                ("", "All locations"),
                ("soccer", "Soccer fields"),
                ("rescue", "Rescue fields"),
                ("rooms", "Rooms"),
            ],
            add_groups=[] if locked else self.add_groups(),
            soccer_leagues=offered[Field.Group.SOCCER],
            rescue_leagues=offered[Field.Group.RESCUE],
            panel_data={
                "locations": locations,
                "types": {
                    group: field_types.choices(self.tournament, group)
                    for group in Field.TYPED_GROUPS
                },
                # A soccer field's type ticks the leagues set to that type (LF-05).
                "leagueTypes": {
                    lg.pk: lg.table_type
                    for lg in leagues
                    if Field.group_for(lg) == Field.Group.SOCCER and lg.table_type
                },
                "writableLeagues": {
                    group: offered[f"{group}_writable"] for group in Field.TYPED_GROUPS
                },
                "addGroups": [] if locked else self.add_groups(),
                "usedNames": list(self.tournament.fields.values_list("name", flat=True)),
                "maxBulk": MAX_BULK,
                "panel": panel,
                "selected": self.request.GET.get("location", ""),
            },
            can_types=Cap.TOURNAMENT_FIELDS_MANAGE in self.staff.caps(),
            page_url=self.page_url(self.request.GET),
        )
        return ctx

    # --- writing -------------------------------------------------------------------------

    def locked_post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action == "add":
            return self._add(request)
        if action not in ("save", "delete"):
            return HttpResponseBadRequest("Unknown action.")
        location = get_object_or_404(
            Field.objects.prefetch_related("leagues"),
            pk=request.POST.get("pk") if str(request.POST.get("pk", "")).isdigit() else 0,
            tournament=self.tournament,
        )
        if not may_edit_location(self.staff, location, self.tournament):
            messages.error(request, f"You may not change {location.name}.")
            return redirect(self.page_url(request.POST))
        if action == "delete":
            return self._delete(request, location)
        return self._save(request, location)

    def _refused(self, request, panel: dict):
        response = self.render_to_response(self.get_context_data(panel=panel))
        response.status_code = 400
        return response

    def _save(self, request, location):
        post = request.POST
        leagues = post.getlist("leagues")
        data = {
            "name": " ".join(post.get("name", "").split()),
            "short_name": post.get("short_name", "") or location.short_name,
            "table_type": post.get("table_type", ""),
            "feature_table": post.get("feature_table", ""),
            "is_test": post.get("is_test", ""),
            "scope": LISTED_LEAGUES if leagues else ANY_LEAGUE,
            "leagues": leagues,
        }
        form = FieldForm(
            data,
            instance=location,
            tournament=self.tournament,
            writable_leagues=self.writable_leagues(),
        )
        # Names differ by more than case (a room "Stage" and a "stage" would be one place).
        taken = Field.objects.filter(tournament=self.tournament, name__iexact=data["name"])
        if form.is_valid():
            if taken.exclude(pk=location.pk).exists():
                form.add_error("name", f"{data['name']!r} is already in use; pick another name.")
            else:
                try:
                    with transaction.atomic():  # a savepoint: the page is shown again after
                        form.save()
                except IntegrityError:
                    form.add_error("name", "This name is already in use in this tournament.")
        if form.errors:
            text = " ".join(str(m) for errors in form.errors.values() for m in errors)
            values = {k: v for k, v in data.items() if k != "scope"}
            return self._refused(
                request, {"mode": "edit", "id": location.pk, "values": values, "error": text}
            )
        messages.success(request, f"Saved {form.instance.name}.")
        return redirect(self.page_url(post))

    def _add(self, request):
        post = request.POST
        state = {
            "group": post.get("group", ""),
            "table_type": post.get("table_type", ""),
            "prefix": " ".join(post.get("prefix", "").split()),
            "count": post.get("count", "").strip(),
            "leagues": post.getlist("leagues"),
        }
        error, chosen = self._check_add(state)
        made = []
        if not error:
            try:
                with transaction.atomic():  # a savepoint: the page is shown again after
                    made = add_fields(
                        self.tournament,
                        prefix=state["prefix"],
                        count=int(state["count"]),
                        table_type=state["table_type"],
                        leagues=chosen,
                        group=state["group"],
                    )
            except NamesError as exc:
                error = str(exc)
            except IntegrityError:
                error = "A name is already in use in this tournament. Try another name start."
        if error:
            return self._refused(request, {"mode": "add", "values": state, "error": error})
        names = ", ".join(f.name for f in made[:8])
        if len(made) > 8:
            names += f" and {len(made) - 8} more"
        noun = "room" if state["group"] == Field.Group.ROOM else "field"
        messages.success(request, f"Added {len(made)} {noun}{pluralize(len(made))} ({names}).")
        return redirect(self.page_url(post))

    def _check_add(self, state) -> tuple[str, list[League]]:
        groups = {g["group"] for g in self.add_groups()}
        group = state["group"]
        if group not in groups:
            return "Choose what to add: a soccer field, a rescue field or a room.", []
        if not state["prefix"]:
            return "Enter a name start, like “Field”.", []
        try:
            count = int(state["count"])
        except ValueError:
            count = 0
        if not 1 <= count <= MAX_BULK:
            return f"How many: enter a number from 1 to {MAX_BULK}.", []
        if group == Field.Group.ROOM:
            state["table_type"] = ""
            return "", []
        if state["table_type"] not in dict(field_types.choices(self.tournament, group)):
            return "Choose a field type.", []
        allowed = self.writable_leagues(group)
        group_leagues = [lg for lg in self.tournament.leagues.all() if Field.group_for(lg) == group]
        pool = group_leagues if allowed is None else allowed
        wanted = set(state["leagues"])
        chosen = [lg for lg in pool if str(lg.pk) in wanted]
        if len(chosen) != len(wanted):
            return "Pick only leagues you manage.", []
        # None picked is every league of the group: only for who controls all of them.
        if not chosen and len(pool) < len(group_leagues):
            return "Pick a league you manage for the new fields.", []
        return "", chosen

    def _delete(self, request, location):
        used = uses_of(location)
        if used:
            messages.error(
                request,
                f"{location.name} is not deleted: it is used by {' and '.join(used)}. "
                "Move them to another location first.",
            )
            query = self.page_url(request.POST)
            sep = "&" if "?" in query else "?"
            return redirect(f"{query}{sep}location={location.pk}")
        name = location.name
        location.delete()
        messages.success(request, f"Deleted {name}.")
        return redirect(self.page_url(request.POST))


class OldFieldsPageView(CapabilityRequiredMixin, View):
    """The old Fields pages (the tournament's list, add and field pages, a league's, rescue's):
    the Fields & rooms page, on that sport or field. The page's own gate."""

    required_caps = Cap.SCHEDULE_VIEW
    sport = None  # rescue's old page passes "rescue"
    http_method_names = ["get", "head", "options"]

    def get(self, request, slug, pk=None, abbrev=None):
        query = QueryDict(mutable=True)
        if abbrev is not None:
            league = League.objects.filter(tournament__slug=slug, abbrev=abbrev).first()
            if league is not None and league.league_type in SHOW_GROUPS:
                query["sport"] = league.league_type
        if self.sport:
            query["sport"] = self.sport
        if pk is not None:
            query["location"] = pk
        url = reverse("tournament:locations", kwargs={"slug": slug})
        return redirect(f"{url}?{query.urlencode()}" if query else url)
