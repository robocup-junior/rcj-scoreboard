"""The Fields & rooms page (``fields/``): every location of the tournament on the calendar.

The calendar shows the locations as columns and only the venue-wide calendar items (ceremonies,
lunch, avoid and try-to-avoid blocks); no matches, runs or team items
(``core.calendar.page.venue_only``); its grid keeps its own per-user size (``grid_size``
"venue"). A click on a column header opens that location's edit card below the grid (name,
type, leagues, open and closed times, More, Save / Cancel / Delete). The toolbar's Show is a
grouped pick list (``?show=``: leagues of the soccer and rescue fields, Rooms, Other locations).
``?sport=soccer|rescue|onstage|rooms`` is a sport's sidebar entry: only that sport's leagues are
in Show and only its fields, the rooms and the other locations are shown (OnStage has no fields).
Field types (``?field_type=1v1,line``, the calendar's own filter) keeps the fields of the picked
types, soccer and rescue alike.

"+ Add fields" is its own page (``fields/add/``, ``FieldsAddView``): what to add (with the edit
card's More options for every new field), and the venue calendar of the chosen day with the new
columns drawn next to their group's; the fields are numbered from a name start, or named by a list of
full names, one per line. A calendar item's "Set up “X”…" opens it in a new tab for
one room named exactly as typed (``?from=item&name=X``); its Save hands the room back to the
item's tab and closes this one (``locations/saved.html``).

Reading needs ``schedule.view`` (the calendar's own gate). A write is per location:
``may_edit_location``. Every POST of the page is the edit card's form (``action`` = ``save`` or
``delete``); the add page posts its own form. Both run under the tournament lock; a refused save
or add shows the page again with what was typed.
"""

from __future__ import annotations

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.http import HttpResponseBadRequest, QueryDict
from django.shortcuts import get_object_or_404, redirect
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.views import View
from django.views.generic import TemplateView

from core.calendar.component import app_page_context
from core.calendar.hours import TournamentHours
from core.calendar.page import build_calendar_data, venue_only
from core.concurrency import page_submitted
from core.fields import types as field_types
from core.fields.setup import (
    DEFAULT_PREFIX,
    MAX_BULK,
    NamesError,
    add_fields,
    derive_short_name,
    quoted,
)
from core.forms.field import ANY_LEAGUE, LISTED_LEAGUES, FieldForm
from core.mixins import CapabilityRequiredMixin, TournamentLockedPostMixin
from core.models import Field, League
from core.roles import Cap
from core.views.calendar import grid_size, may_write_field
from core.web.nav import safe_next_url
from core.web.widgets import PickGroup

#: A sport's sidebar entry (``?sport=``): the groups shown. The shared venue spaces (rooms and
#: other locations) are always there.
SHOW_GROUPS = {
    "soccer": (Field.Group.SOCCER, Field.Group.ROOM, Field.Group.OTHER),
    "rescue": (Field.Group.RESCUE, Field.Group.ROOM, Field.Group.OTHER),
    "onstage": (Field.Group.ROOM, Field.Group.OTHER),
    "rooms": (Field.Group.ROOM, Field.Group.OTHER),
}
#: The Show pick list's field groups: a location of these is picked by the leagues it serves.
_SHOW_FIELDS = ((Field.Group.SOCCER, "Soccer fields"), (Field.Group.RESCUE, "Rescue fields"))
#: What "+ Add fields" may add, with the name start it suggests.
ADD_GROUPS = (
    (Field.Group.SOCCER, "Soccer field", DEFAULT_PREFIX),
    (Field.Group.RESCUE, "Rescue field", "Line"),
    (Field.Group.ROOM, "Room", "Interview room"),
)
#: The query keys a POST carries back to the page (its filters).
_KEPT = ("sport", "show", "field_type", "day")
#: How many users of a location the delete refusal names before "and N more".
_NAMED = 5


def _controls(staff, league) -> bool:
    """Whether the caller may change the fields of ``league``: the fields capability, or for a
    rescue league its committee (``league.configure``, the old rescue Fields page's rule)."""
    caps = staff.caps(league)
    if Cap.TOURNAMENT_FIELDS_MANAGE in caps:
        return True
    return league.league_type == League.Type.RESCUE and Cap.LEAGUE_CONFIGURE in caps


def may_add_rooms(staff) -> bool:
    """Who may add rooms (on "+ Add fields", or from a calendar item): hosts, as for their edits
    (``may_edit_location``)."""
    return staff.everything


def may_edit_location(staff, field, tournament) -> bool:
    """Who may rename, retype, re-league or delete ``field``: whoever may set its hours
    (``may_write_field``), and for a rescue field the rescue committee in every league it serves
    (a field listing no league serves every rescue league). Rooms: hosts. Other locations: hosts,
    or the fields capability in every OnStage league it serves (OnStage leagues play in that
    group, ``Field.LEAGUE_GROUPS``; a location listing no league serves all of them)."""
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
    tournament's (``core.calendar.hours``: a day nobody painted follows the default)."""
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
        ("calendar item", "calendar items", _calendar_items_on(field)),
    )
    for one, many, names in groups:
        if not names:
            continue
        shown = ", ".join(names[:_NAMED])
        if len(names) > _NAMED:
            shown += f" and {len(names) - _NAMED} more"
        out.append(f"{len(names)} {one if len(names) == 1 else many} ({shown})")
    return out


def _calendar_items_on(field) -> list[str]:
    """Calendar items on ``field`` now or in what their teams see (the published snapshot):
    a published item keeps its room until its move to another room is published too."""
    from core.models import TeamEvent

    names = {e.pk: e.name for e in field.team_events.all()}
    published = TeamEvent.objects.filter(
        tournament_id=field.tournament_id, published_snapshot__isnull=False
    ).only("pk", "name", "published_snapshot")
    names |= {e.pk: e.name for e in published if field.pk in e.published_snapshot.get("tables", ())}
    return sorted(names.values())


class LocationsView(TournamentLockedPostMixin, CapabilityRequiredMixin, TemplateView):
    """``fields/``: the Fields & rooms page and its edit card's POSTs."""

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
                allowed = may_add_rooms(self.staff)
            else:
                writable = self.writable_leagues(group)
                allowed = writable is None or bool(writable)
            if allowed:
                out.append({"group": group, "label": label, "prefix": prefix})
        return out

    def show_list(self, leagues, preset: str) -> tuple[list, list[str]]:
        """The Show pick list and what is picked (``?show=``): the leagues of each field group
        (``"soccer:<pk>"``: the fields serving it), then Shared locations (Rooms, Other). A sport's
        sidebar entry (``preset``) lists only its own leagues."""
        offered = SHOW_GROUPS.get(preset) or tuple(Field.Group.values)
        groups = []
        for group, label in _SHOW_FIELDS:
            items = [
                (f"{group}:{lg.pk}", f"{lg.name} ({lg.abbrev})")
                for lg in leagues
                if Field.group_for(lg) == group
            ]
            if group in offered and items:
                groups.append((PickGroup(label), items))
        groups.append(
            (PickGroup("Shared locations"), [("rooms", "Rooms"), ("other", "Other locations")])
        )
        values = {value for _g, items in groups for value, _label in items}
        picked = [v for v in self.request.GET.get("show", "").split(",") if v in values]
        return groups, picked

    def calendar_context(self, preset: str) -> dict:
        """The venue calendar (``venue_only``) with the sport preset ``preset``."""
        data = venue_only(build_calendar_data(self.tournament, self.staff))
        page = app_page_context(
            self.tournament, self.staff, self.request.GET, self.request.get_full_path(), data=data
        )
        page["view"] = page["page_state"]["view"] = "calendar"
        page["page_state"]["show"] = preset
        return {**page, "venue": True, "show": preset, "data": data}

    def _field_picker_context(self):
        leagues = list(self.tournament.leagues.order_by("order", "name"))
        offered, writable = {}, {}
        for group in Field.TYPED_GROUPS:
            mine = [lg for lg in leagues if Field.group_for(lg) == group]
            offered[group] = [(lg.pk, f"{lg.name} ({lg.abbrev})") for lg in mine]
            pool = self.writable_leagues(group)
            writable[group] = [lg.pk for lg in (mine if pool is None else pool)]
        types = {group: field_types.choices(self.tournament, group) for group in Field.TYPED_GROUPS}
        shared_ctx = {
            "type_choices": list(types.items()),
            "soccer_leagues": offered[Field.Group.SOCCER],
            "rescue_leagues": offered[Field.Group.RESCUE],
        }
        # A soccer field's type ticks the leagues set to that type (LF-05).
        shared_data = {
            "types": types,
            "leagueTypes": {
                lg.pk: lg.table_type
                for lg in leagues
                if Field.group_for(lg) == Field.Group.SOCCER and lg.table_type
            },
            "writableLeagues": writable,
        }
        return leagues, shared_ctx, shared_data

    def get_context_data(self, panel=None, **kwargs):
        ctx = super().get_context_data(**kwargs)
        show = self.show()
        page = self.calendar_context(show)
        data = page["data"]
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
                "token": FieldForm.location_token(f),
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
        leagues, picker_ctx, picker_data = self._field_picker_context()
        show_groups, show_picked = self.show_list(leagues, show)
        page["page_state"]["showPicks"] = show_picked
        add_url = reverse("tournament:locations_add", kwargs={"slug": self.tournament.slug})
        ctx.update(page)
        ctx.update(
            **picker_ctx,
            show_groups=show_groups,
            show_picked=show_picked,
            add_url=f"{add_url}?sport={show}" if show else add_url,
            add_groups=[] if locked else self.add_groups(),
            panel_data={
                "locations": locations,
                **picker_data,
                "panel": panel,
                "selected": self.request.GET.get("location", ""),
            },
            can_types=Cap.TOURNAMENT_FIELDS_MANAGE in self.staff.caps(),
            page_url=self.page_url(self.request.GET),
            grid_size=grid_size(self.request, self.tournament, "venue"),
        )
        return ctx

    # --- writing -------------------------------------------------------------------------

    def locked_post(self, request, *args, **kwargs):
        action = request.POST.get("action")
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
        response.status_code = 409 if panel.get("stale") else 400
        return response

    def _save(self, request, location):
        post = request.POST
        leagues = post.getlist("leagues")
        name = " ".join(post.get("name", "").split())
        short = post.get("short_name", "") or location.short_name
        # The form posts the old short name back: one derived from the old name follows a rename.
        if short == location.short_name == derive_short_name(location.name) and name:
            short = derive_short_name(name) or short
        data = {
            "name": name,
            "short_name": short,
            "table_type": post.get("table_type", ""),
            # As on the add page: a test field is a soccer or rescue field, a feature field a
            # soccer one; the flags are dropped for any other location.
            "feature_table": post.get("feature_table", "")
            if location.group == Field.Group.SOCCER
            else "",
            "is_test": post.get("is_test", "") if location.group in Field.TYPED_GROUPS else "",
            "scope": LISTED_LEAGUES if leagues else ANY_LEAGUE,
            "leagues": leagues,
        }
        if page_submitted(post):
            data["token"] = post.get("token", "")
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
                request,
                {
                    "mode": "edit",
                    "id": location.pk,
                    "values": values,
                    "error": text,
                    "stale": form.stale,
                },
            )
        messages.success(request, f"Saved {form.instance.name}.")
        return redirect(self.page_url(post))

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


class FieldsAddView(LocationsView):
    """``fields/add/``: add several fields or rooms of one group, numbered or named in full. A card
    with what to add (group, type, name start and how many, or full names, leagues) and under it the venue calendar of the
    chosen day with the new columns drawn, dashed, next to their group's (``locations_add.js``).
    Save adds them and goes back to Fields & rooms (on the same ``?sport=``); Cancel goes back."""

    template_name = "locations/add.html"
    #: The group "+ Add fields" starts with, by the sport preset it was opened from.
    PRESET_GROUP = {
        "soccer": Field.Group.SOCCER,
        "rescue": Field.Group.RESCUE,
        "onstage": Field.Group.ROOM,
        "rooms": Field.Group.ROOM,
    }

    def from_item(self) -> bool:
        """Opened from a calendar item ("Set up “X”…"): one room, named exactly as typed."""
        return (self.request.POST or self.request.GET).get("from") == "item"

    def add_groups(self) -> list[dict]:
        groups = super().add_groups()
        if self.from_item():
            return [g for g in groups if g["group"] == Field.Group.ROOM]
        return groups

    def get(self, request, *args, **kwargs):
        if self.from_item() and not may_add_rooms(self.staff):
            raise PermissionDenied("You may not add rooms.")
        # Nothing to add (an archive, or a caller who may add nothing): the Fields & rooms page.
        if self.tournament.is_archived or not self.add_groups():
            return redirect(self.page_url(request.GET))
        return super().get(request, *args, **kwargs)

    def get_context_data(self, values=None, error="", **kwargs):
        ctx = super(LocationsView, self).get_context_data(**kwargs)
        groups = self.add_groups()
        allowed = [g["group"] for g in groups]
        preset = self.show()
        state = dict(values or {})
        if self.from_item() and values is None:
            state["prefix"] = " ".join(self.request.GET.get("name", "").split())
            state["count"] = "1"
        if state.get("group") not in allowed:
            start = self.PRESET_GROUP.get(preset)
            state["group"] = start if start in allowed else allowed[0]
        _leagues, picker_ctx, picker_data = self._field_picker_context()
        ctx.update(self.calendar_context(preset), add_preview=True)
        ctx.update(
            **picker_ctx,
            values=state,
            error=error,
            add_groups=groups,
            group_choices=[(g["group"], f"{g['label']}s") for g in groups],
            cancel_url=self.page_url(self.request.GET),
            from_item=self.from_item(),
            next_url=safe_next_url(self.request) or "",
            add_data={
                "exact": self.from_item(),
                "groups": groups,
                "values": state,
                **picker_data,
                "groupLabels": dict(Field.Group.choices),
                "usedNames": list(self.tournament.fields.values_list("name", flat=True)),
                "maxBulk": MAX_BULK,
                "maxName": Field._meta.get_field("name").max_length,
                "maxShort": Field._meta.get_field("short_name").max_length,
                "usedShortNames": list(self.tournament.fields.values_list("short_name", flat=True)),
            },
            max_bulk=MAX_BULK,
        )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        post = request.POST
        if self.from_item() and not may_add_rooms(self.staff):
            raise PermissionDenied("You may not add rooms.")
        if not self.add_groups():
            messages.error(request, "You may not add fields or rooms.")
            return redirect(self.page_url(post))
        state = {
            "group": post.get("group", ""),
            "table_type": post.get("table_type", ""),
            "prefix": " ".join(post.get("prefix", "").split()),
            "count": post.get("count", "").strip(),
            "names": "" if self.from_item() else post.get("names", ""),
            "leagues": post.getlist("leagues"),
            # The edit card's More options, for every new field: as there, a test field is a
            # soccer or rescue field and a feature field a soccer one.
            "is_test": bool(post.get("is_test")),
            "feature_table": bool(post.get("feature_table")),
        }
        group = state["group"]
        state["is_test"] &= group in Field.TYPED_GROUPS
        state["feature_table"] &= group == Field.Group.SOCCER
        names = [n for line in state["names"].splitlines() if (n := " ".join(line.split()))]
        error, chosen = self._check_add(state, names)
        if self.from_item():
            names = [state["prefix"]]
        made = []
        if not error:
            try:
                with transaction.atomic():  # a savepoint: the page is shown again after
                    made = add_fields(
                        self.tournament,
                        prefix=state["prefix"],
                        count=0 if names else int(state["count"]),
                        table_type=state["table_type"],
                        leagues=chosen,
                        group=state["group"],
                        is_test=state["is_test"],
                        feature_table=state["feature_table"],
                        names=names or None,
                    )
            except NamesError as exc:
                error = str(exc)
            except IntegrityError:
                hint = "name" if names else "name start"
                error = f"A name is already in use in this tournament. Try another {hint}."
        if error:
            response = self.render_to_response(self.get_context_data(values=state, error=error))
            response.status_code = 400
            return response
        if self.from_item():
            # The calendar item's tab gets the room and closes this one; without that tab the
            # page stays, saying so, with a link back.
            (room,) = made
            back = safe_next_url(request) or reverse(
                "tournament:team_event_create", kwargs={"slug": self.tournament.slug}
            )
            return self.response_class(
                request=request,
                template="locations/saved.html",
                context={
                    **super(LocationsView, self).get_context_data(),
                    "room": room,
                    "back_url": back,
                    "added": {"type": "rcj:location-added", "id": room.pk, "label": room.name},
                },
                using=self.template_engine,
            )
        names = ", ".join(f.name for f in made[:8])
        if len(made) > 8:
            names += f" and {len(made) - 8} more"
        noun = "room" if state["group"] == Field.Group.ROOM else "field"
        messages.success(request, f"Added {len(made)} {noun}{pluralize(len(made))} ({names}).")
        return redirect(self.page_url(post))

    def _check_numbering(self, state) -> str:
        """Name start and How many (from a calendar item: the one name)."""
        if not state["prefix"]:
            if self.from_item():
                return "Enter a name."
            return "Enter a name start, like “Field”."
        try:
            count = int(state["count"])
        except ValueError:
            count = 0
        if not 1 <= count <= MAX_BULK:
            return f"How many: enter a number from 1 to {MAX_BULK}."
        if self.from_item() and count != 1:
            return "Only one location is set up at a time from a calendar item."
        return ""

    def _check_add(self, state, names: list[str]) -> tuple[str, list[League]]:
        groups = {g["group"] for g in self.add_groups()}
        group = state["group"]
        if group not in groups:
            return "Choose what to add: a soccer field, a rescue field or a room.", []
        if len(names) > MAX_BULK:
            over = quoted(names[MAX_BULK:])
            error = f"Enter at most {MAX_BULK} names. Over the limit: {over}."
        else:
            error = "" if names else self._check_numbering(state)
        if error:
            return error, []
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
