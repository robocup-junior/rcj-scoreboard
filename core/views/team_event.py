"""Calendar events: the old list URL, the Add events screen and its edit mode, and Discard the
change (#435).

Who may change an event (C-CAL-1): a host any event; anyone else who may edit the schedule of
some league any event except one for the whole competition (nothing selected in the scope),
which is host-only. Saving an event that touches leagues the caller may not schedule asks for
a confirmation first. The writes are services in ``core.team_events.writes``; this module reads,
validates the form and shows the warnings. Cancel and delete are in
``core.views.team_event_confirm``, the publish fallback in ``core.views.team_event_publish``.
"""

import datetime
import json
import zoneinfo
from functools import cached_property
from urllib.parse import urlencode

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.utils.dateparse import parse_datetime
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext, pgettext
from django.views import View
from django.views.generic import TemplateView

from core import audience as audience_module
from core import audience_readers
from core.calendar.hours import day_time
from core.concurrency import FORM_STALE, posted_token_matches, token_for
from core.forms.team_event import AddEventsForm, EditEventForm
from core.mixins import (
    CapabilityRequiredMixin,
    TournamentLockedPostMixin,
    role_denied_message,
)
from core.roles import Cap
from core.team_events import categories as cats
from core.team_events.models import SCHEDULING_CHOICES, SEAT_ROWS, TeamEvent
from core.team_events.overlaps import summarise
from core.team_events.service import (
    TeamEventError,
    TeamEventNeedsConfirmation,
    can_edit_event,
    event_league_ids,
    scope_league_ids_of_data,
    unschedulable_leagues,
)
from core.team_events.writes import (
    change_lines,
    discard_changes,
    discard_texts,
    save_team_event,
    save_team_events,
    still_seen_by,
)
from core.web.nav import safe_next_url


class _EventAccessMixin(CapabilityRequiredMixin):
    """Page gate: anyone who can see the schedule; writers need ``schedule.edit`` somewhere.
    ``can_edit`` is the per-event rule."""

    required_caps = {"GET": Cap.SCHEDULE_VIEW, "POST": Cap.SCHEDULE_EDIT}

    @cached_property
    def editable_leagues(self):
        return [
            league
            for league in self.tournament.leagues.order_by("order", "abbrev")
            if Cap.SCHEDULE_EDIT in self.staff.caps(league)
        ]

    @cached_property
    def is_host(self) -> bool:
        return Cap.TOURNAMENT_SETTINGS in self.staff.caps()

    def can_edit(self, event) -> bool:
        return can_edit_event(self.staff, event, editable=self.editable_leagues)

    def may_publish(self, event) -> bool:
        """Publishing and taking back stay with the caller's own leagues, even though one event
        at a time may be edited across leagues (with a confirmation): a host may any event,
        anyone else the events that touch a league they schedule."""
        mine = {league.pk for league in self.editable_leagues}
        return self.is_host or bool(event_league_ids(event) & mine)

    def event_queryset(self):
        return self.tournament.team_events.prefetch_related(
            "leagues", "teams__league", "staff_referees", "staff_users", "fields", *SEAT_ROWS
        )


# --- The list --------------------------------------------------------------------------


class TeamEventListView(_EventAccessMixin, TemplateView):
    """The old events page is the calendar's list view now: this URL redirects there (the
    league, day and team filters carry over)."""

    def get(self, request, *args, **kwargs):
        params = {"view": "list"}
        get = request.GET
        if get.get("league", "").isdigit():
            params["league"] = get["league"]
        if get.get("team", "").isdigit():
            params["team"] = get["team"]
        if get.get("day"):
            params["day"] = get["day"]
        return redirect(self.url("tournament:calendar") + "?" + urlencode(params))


# --- Create and edit -------------------------------------------------------------------


def _category_info(tournament) -> dict:
    """What the screen says about each category: its label and colour, its default Scheduling and
    Public, and the values its default audience ticks in the tree (the screen presets them until
    the user picks)."""
    labels = dict(SCHEDULING_CHOICES)
    return {
        c.key: {
            "label": c.shown,
            "colour": c.colour,
            "scheduling": c.default_scheduling,
            "schedulingLabel": labels.get(c.default_scheduling, labels[""]),
            "public": c.default_public,
            "who": audience_module.to_values(c.default_who),
        }
        for c in cats.categories_of(tournament, for_events=True)
    }


class _ScreenMixin:
    """The calendar item page, adding (several items at once) and editing (one): one template of
    cards, the small calendar beside them (``calendar/_mini.html``) with the items drawn as the
    proposed layer, the same write path."""

    template_name = "team_events/add_events.html"
    edit = False

    def screen_context(
        self, form, *, warnings=(), errors=(), foreign=(), leagues_ok=False, mini=None, **extra
    ):
        from core.calendar.component import mini_context
        from core.fields.locations import SHARED_HEADING
        from core.views.locations import may_add_rooms

        # A location the search does not find: "Set up “X”…" opens the room page in a new tab.
        setup = ""
        if may_add_rooms(self.staff) and not self.tournament.is_archived:
            setup = self.url("tournament:locations_add") + "?sport=rooms&from=item"
        return self.get_context_data(
            form=form,
            warnings=summarise(list(warnings)),
            warning_count=len(warnings),
            service_errors=list(errors),
            foreign_leagues=list(foreign),
            foreign_names=", ".join(league.abbrev for league in foreign),
            leagues_confirmed=leagues_ok,
            cancel_url=safe_next_url(self.request) or self.url("tournament:calendar"),
            next_url=safe_next_url(self.request) or "",
            plan_url=self.url("tournament:event_plan"),
            probe_url=self.url("tournament:event_probe"),
            edit=self.edit,
            category_info=_category_info(self.tournament),
            room_setup_url=setup,
            shared_heading=SHARED_HEADING,
            **extra,
            **mini_context(self.tournament, self.staff, **(mini or {})),
        )

    def _commit_event_form(self, request, form, *, touched, do_save, success_message):
        foreign = unschedulable_leagues(
            self.staff, self.tournament, touched, editable=self.editable_leagues
        )
        leagues_ok = request.POST.get("confirm_leagues") == "1"
        if foreign and not leagues_ok:
            return self.render(form, status=400, foreign=foreign)
        try:
            result = do_save(request.POST.get("confirm_overlaps") == "1")
        except TeamEventNeedsConfirmation as exc:
            return self.render(
                form, status=400, warnings=exc.warnings, leagues_ok=leagues_ok and bool(foreign)
            )
        except TeamEventError as exc:
            return self.render(
                form, status=400, errors=exc.errors, leagues_ok=leagues_ok and bool(foreign)
            )
        except TeamEvent.DoesNotExist:
            raise Http404 from None
        messages.success(request, success_message(result))
        return redirect(safe_next_url(request) or self.url("tournament:calendar"))


class TeamEventCreateView(_ScreenMixin, _EventAccessMixin, TemplateView):
    """The Add calendar items page (P-C16, EVT-3): the cards, and the small calendar beside them
    with the items it will create drawn as proposed items. A drag on a table, the Add event
    button, a series and the Breaks step all arrive here (prefilled) and write through
    ``save_team_events``; everything is created as drafts."""

    template_name = "team_events/add_events.html"
    required_caps = Cap.SCHEDULE_EDIT

    def get_form(self):
        offered = list(self.tournament.leagues.order_by("order", "abbrev"))
        kwargs = {"tournament": self.tournament, "leagues": offered, "can_global": self.is_host}
        if self.request.method == "POST":
            return AddEventsForm(self.request.POST, **kwargs)
        return AddEventsForm(initial=self.initial(), **kwargs)

    def initial(self):
        """From the calendar (a drag: ``date``, ``start``, ``end``, ``tables``, ``leagues``) or a
        link (``kind``, ``name``, ``when``, ``instances``). The form validates every value."""
        get = self.request.GET
        initial = {}
        if get.get("name"):
            initial["name"] = get["name"]
        if get.get("kind"):
            initial["categories"] = [get["kind"]]
        if get.get("categories"):  # the first category is the primary one
            initial["categories"] = [c.strip() for c in get["categories"].split(",") if c.strip()]
        if get.get("length", "").isdigit() and 1 <= int(get["length"]) <= 480:
            initial["length"] = int(get["length"])
        if get.get("table", "").isdigit():
            initial["tables"] = [get["table"]]
        if get.get("when") in ("once", "multiple", "per_team"):
            initial["when"] = get["when"]
        if get.get("instances", "").isdigit():
            initial["instances"] = int(get["instances"])
        if get.getlist("leagues"):
            # A drag on the calendar names leagues: the teams of those leagues.
            initial["audience"] = [f"l:teams:{v}" for v in get.getlist("leagues") if v.isdigit()]
        if get.getlist("tables"):
            initial["tables"] = [v for v in get.getlist("tables") if v.isdigit()]
        try:
            if get.get("date") and get.get("start") and get.get("end"):
                begin = datetime.time.fromisoformat(get["start"])
                finish = datetime.time.fromisoformat(get["end"])
                minutes = (finish.hour * 60 + finish.minute) - (begin.hour * 60 + begin.minute)
                if minutes > 0:
                    initial["length"] = minutes
        except ValueError:
            pass
        return initial

    def prefill(self) -> dict:
        """What the screen's script starts from: the dragged day and start."""
        get = self.request.GET
        out = {}
        if get.get("date") or get.get("day"):
            out["day"] = get.get("date") or get.get("day")
        if get.get("start"):
            out["start"] = get["start"]
        return out

    def mini(self) -> dict:
        """Where the small calendar opens before anything is placed: on the dragged day, time and
        location (else on the tournament's first day)."""
        pre, initial = self.prefill(), self.initial()
        try:
            day = datetime.date.fromisoformat(pre.get("day", "")).isoformat()
        except ValueError:
            return {}
        try:
            begin = datetime.time.fromisoformat(pre.get("start", ""))
        except ValueError:
            return {"day": day}
        start = begin.hour * 60 + begin.minute
        return {
            "day": day,
            "start": start,
            "end": start + initial.get("length", 60),
            "held": [int(t) for t in initial.get("tables", [])],
        }

    def render(self, form, *, status=200, warnings=(), errors=(), foreign=(), leagues_ok=False):
        ctx = self.screen_context(
            form,
            warnings=warnings,
            errors=errors,
            foreign=foreign,
            leagues_ok=leagues_ok,
            mini=self.mini(),
            prefill=self.prefill(),
        )
        response = self.render_to_response(ctx)
        response.status_code = status
        return response

    def get(self, request, *args, **kwargs):
        return self.render(self.get_form())

    def post(self, request, *args, **kwargs):
        form = self.get_form()
        if not form.is_valid():
            return self.render(form, status=400)
        data = form.batch_data()
        touched = set()
        for item in form.items:
            one = data
            if item["team"]:
                one = {
                    **data,
                    "teams": [item["team"]],
                    "audience": audience_readers.for_team(
                        data["audience"], item["team"].pk, item["team"].league.league_type
                    ),
                }
            touched |= scope_league_ids_of_data(self.tournament, one)
        items = [
            {
                **item,
                "name": item["name"],
                "tables": item["tables"] or list(form.cleaned_data.get("tables") or []),
            }
            for item in form.items
        ]
        return self._commit_event_form(
            request,
            form,
            touched=touched,
            do_save=lambda confirm: save_team_events(self.tournament, data, items, confirm=confirm),
            success_message=lambda created: (
                ngettext(
                    "Added %(n)s calendar item, not published yet. Publish them when they are "
                    "final.",
                    "Added %(n)s calendar items, not published yet. Publish them when they are "
                    "final.",
                    len(created),
                )
                % {"n": len(created)}
            ),
        )


class _EventObjectMixin:
    """Edit, cancel and delete: the gate is the event's own scope."""

    required_caps = Cap.SCHEDULE_EDIT

    @cached_property
    def event(self):
        return get_object_or_404(self.event_queryset(), pk=self.kwargs["pk"])

    def has_required_role(self, user, tournament) -> bool:
        return self.can_edit(self.event) and super().has_required_role(user, tournament)

    def permission_denied_message(self) -> str:
        if self.event.is_competition_wide:
            return role_denied_message("organizers", self.tournament)
        return super().permission_denied_message()

    def status_line(self) -> dict:
        from core.publish import state as publish_state

        event = self.event
        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        state = publish_state.state(event)
        line = {
            "state": state,
            "label": publish_state.label(state),
            "tone": publish_state.STATE_TONES[state],
            "publish_url": self.url("tournament:team_event_publish") + f"?event={event.pk}",
            "take_back_url": self.url("tournament:team_event_take_back", pk=event.pk),
            "may_publish": self.may_publish(event),
            "discard_url": self.url("tournament:team_event_discard", pk=event.pk),
        }
        if state == publish_state.CHANGED:
            changes = change_lines(event, tz)
            replaces, by = discard_texts(event, tz)
            seen_start = event.published_snapshot.get("start")
            moved = seen_start != event.publish_snapshot()["start"]
            line.update(
                since=day_time(event.updated_at.astimezone(tz)),
                changes=changes,
                still=(
                    _("%(people)s still see %(time)s")
                    % {
                        "people": still_seen_by(event),
                        "time": f"{parse_datetime(seen_start).astimezone(tz):%H:%M %Z}",
                    }
                    if moved
                    else ""
                ),
                replaces=replaces,
                by=by,
            )
        return line


class TeamEventUpdateView(
    TournamentLockedPostMixin, _EventObjectMixin, _ScreenMixin, _EventAccessMixin, TemplateView
):
    """The calendar item page in edit mode (P-C16', AUD-4, AUD-5 b): the same template and the
    same write path with one item, the event at its time, drawn in the small calendar where it is
    dragged and resized (its Day and From-to follow). The title's pill says what people see; the
    status line offers "Reset to published version", the action row Publish ("Publish the change") and
    Unpublish."""

    edit = True
    required_caps = Cap.SCHEDULE_EDIT

    @property
    def form_title(self):
        return _("Edit calendar item: %(name)s") % {"name": self.event.name}

    def get_form(self):
        offered = list(self.tournament.leagues.order_by("order", "abbrev"))
        kwargs = {
            "tournament": self.tournament,
            "leagues": offered,
            "can_global": self.is_host,
            "event": self.event,
        }
        if self.request.method == "POST":
            return EditEventForm(self.request.POST, **kwargs)
        return EditEventForm(initial=self.initial(), **kwargs)

    def initial(self):
        event = self.event
        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        start, end = event.starts_at.astimezone(tz), event.ends_at.astimezone(tz)
        item = {
            "start": start.strftime("%Y-%m-%dT%H:%M"),
            "end": end.strftime("%Y-%m-%dT%H:%M"),
            "tables": [f.pk for f in event.held_fields],
            "team": None,
            "name": event.name,
        }
        return {
            "name": event.name,
            "categories": list(event.categories or [event.kind]),
            "tables": list(event.fields.all()),
            "audience": audience_readers.effective(event),
            "scheduling": event.scheduling,
            "grid_after": event.grid_after,
            "custom_start": event.custom_start,
            "staff": event.staff,
            "public": event.public,
            "items_json": json.dumps([item]),
        }

    def reminders_now(self) -> dict:
        """What is in effect for this event (with where it comes from) and the rows to edit."""
        from core.notifications import reminders, reminders_describe

        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        sel = reminders_describe.selection(self.tournament, [f"event:{self.event.pk}"])
        rules = reminders.load_rules(self.tournament)
        eff = reminders.effective_with_source(rules, sel[0].target) if sel else None
        token = reminders.edit_token(
            self.tournament, (r for r in rules if sel and reminders.matches(r, sel[0].target))
        )
        if eff is None:
            return {"text": _("none"), "rows": [], "at": [], "token": token}
        return {
            "token": token,
            "text": _("%(reminders)s · from %(source)s")
            % {
                "reminders": reminders_describe._words(eff.befores, eff.fixed_times, tz),
                "source": reminders_describe._source(eff),
            },
            "rows": reminders.rows(eff.befores),
            "at": [reminders_describe.local_iso(m, tz) for m in eff.fixed_times],
            "befores": eff.befores,
            "own": eff.rule is not None and eff.level == "item",
        }

    def item_box(self) -> dict:
        """The box under the form (W3-A17): Cancel or Reinstate, and Delete, each a command whose
        dialog texts are the views' own. "foreign": leagues whose schedule the caller may not edit
        (today's tick, now in the dialog)."""
        event = self.event
        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        starts = event.starts_at.astimezone(tz)
        when = date_format(starts, pgettext("date format", "l j F, H:i T"))
        lead = f"{when} \u00b7 {cats.shown_label(event)}"
        if event.place_label:
            lead += f" \u00b7 {event.place_label}"
        foreign = unschedulable_leagues(
            self.staff,
            self.tournament,
            event_league_ids(event),
            editable=self.editable_leagues,
        )
        return {
            "cancelled": event.status == TeamEvent.Status.CANCELLED,
            "token": token_for(event),
            "name": event.name,
            "lead": lead,
            "foreign": ", ".join(league.abbrev for league in foreign),
            "cancel_url": self.url("tournament:team_event_cancel", pk=event.pk),
            "reinstate_url": self.url("tournament:team_event_reinstate", pk=event.pk),
            "delete_url": self.url("tournament:team_event_delete", pk=event.pk),
            "cancel_warning": CANCEL_WARNING,
            "reinstate_warning": REINSTATE_WARNING,
            "delete_warning": DELETE_WARNING,
        }

    def render(self, form, *, status=200, warnings=(), errors=(), foreign=(), leagues_ok=False):
        from core.notifications import reminders, reminders_describe

        now = self.reminders_now()
        rows = now["rows"]
        at = now["at"]
        if form.is_bound and form.reminder_rows is not None:
            rows = reminders.rows(form.reminder_rows[0])
            at = [reminders_describe.local_iso(m, form.tz) for m in form.reminder_rows[1]]
        ctx = self.screen_context(
            form,
            warnings=warnings,
            errors=errors,
            foreign=foreign,
            leagues_ok=leagues_ok,
            prefill={},
            event=self.event,
            form_title=self.form_title,
            status_line=self.status_line(),
            item_box=self.item_box(),
            kind_label=cats.shown_label(self.event),
            reminder_now=now["text"],
            reminder_token=form.data.get("reminder_token", "") if form.is_bound else now["token"],
            reminder_own=now.get("own", False),
            reminder_rows=rows,
            reminder_at=at,
            reminder_units=[name for name, _ in reminders.UNITS],
            mini=self.mini(),
        )
        response = self.render_to_response(ctx)
        response.status_code = status
        return response

    def mini(self) -> dict:
        """The small calendar opens around the event as it is saved; the event's own card is
        hidden there (the page draws it as the item being edited)."""
        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        start, end = self.event.starts_at.astimezone(tz), self.event.ends_at.astimezone(tz)
        minutes = start.hour * 60 + start.minute
        return {
            "day": start.date().isoformat(),
            "start": minutes,
            "end": minutes + max(5, int((end - start).total_seconds() // 60)),
            "held": [f.pk for f in self.event.held_fields],
            "hide": f"event:{self.event.pk}",
        }

    def get(self, request, *args, **kwargs):
        return self.render(self.get_form())

    def locked_post(self, request, *args, **kwargs):
        form = self.get_form()
        if not form.is_valid():
            return self.render(form, status=form.invalid_status)
        if form.reminder_rows is not None and not posted_token_matches(
            self.reminders_now()["token"], request.POST, "reminder_token"
        ):
            from django.core.exceptions import ValidationError

            form.add_error(None, ValidationError(FORM_STALE, code="stale"))
            return self.render(form, status=409)
        data = form.service_data()
        # C-CAL-1: touching leagues the caller may not schedule asks for a confirmation first,
        # for the leagues the event had as well as those it gets.
        touched = scope_league_ids_of_data(self.tournament, data) | event_league_ids(self.event)

        def _save(confirm):
            event = save_team_event(self.tournament, data, event=self.event, confirm=confirm)
            if form.reminder_rows is not None:
                self.save_reminders(event, *form.reminder_rows)
            return event

        return self._commit_event_form(
            request,
            form,
            touched=touched,
            do_save=_save,
            success_message=lambda event: _("Saved %(name)s.") % {"name": event.name},
        )

    def save_reminders(self, event, befores, at):
        """The event's own reminders (an item rule), only when the rows differ from what is in
        effect: an untouched list does not become a rule of its own."""
        from core.notifications import reminders, reminders_describe

        sel = reminders_describe.selection(self.tournament, [f"event:{event.pk}"])
        if not sel:
            return
        eff = reminders.effective_with_source(reminders.load_rules(self.tournament), sel[0].target)
        if list(eff.befores) == list(befores) and list(eff.fixed_times) == list(at):
            return
        verb = reminders_describe.REPLACE if (befores or at) else reminders_describe.REMOVE
        reminders_describe.apply(
            self.tournament,
            {"type": "items"},
            sel,
            verb,
            list(befores),
            user=self.request.user,
            at=list(at),
        )


class TeamEventDiscardView(_EventObjectMixin, _EventAccessMixin, View):
    """ "Reset to published version": the working values go back to what people see (a red confirmation
    on the edit screen names each value). POST only; one audited write."""

    http_method_names = ["post", "options"]
    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        try:
            words = discard_changes(self.tournament, self.event)
        except TeamEvent.DoesNotExist:
            raise Http404 from None
        if words:
            text = _("Discarded the change: %(what)s.") % {"what": ", ".join(words)}
            messages.success(request, text)
        else:
            messages.info(request, _("There was no change to discard."))
        return redirect(self.url("tournament:team_event_edit", pk=self.event.pk))


CANCEL_WARNING = gettext_lazy(
    "A cancelled calendar item stays on the calendar and on the team's schedule as cancelled, and it "
    "stops blocking the teams' time and its field. You can reinstate it on this page."
)
REINSTATE_WARNING = gettext_lazy(
    "The calendar item is scheduled again and blocks the teams' time and its field again."
)
DELETE_WARNING = gettext_lazy(
    "The calendar item disappears for good (the change stays in the Activity log). If it was "
    "published to teams or the public, the people who were told about it and have schedule "
    'change notices on get a "No longer on your schedule" notice (drafts, lunch and '
    "Avoid calendar items tell nobody). If they have seen it, cancel it instead: it then stays "
    "on the schedule as cancelled."
)
