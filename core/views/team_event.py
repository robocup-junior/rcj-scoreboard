"""Calendar events: the host list, the editor, the series generator and the publish step (#435).

Who may change an event (C-CAL-1): a host any event; anyone else who may edit the schedule of
some league any event except one for the whole competition (nothing selected in the scope),
which is host-only. Saving an event that touches leagues the caller may not schedule asks for
a confirmation first. The writes are services in ``core.team_events.service``; this module reads,
validates the form and shows the warnings.
"""

import datetime
import json
import zoneinfo
from functools import cached_property
from urllib.parse import urlencode

from django.contrib import messages
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.template.loader import render_to_string
from django.utils.dateparse import parse_datetime
from django.views import View
from django.views.generic import TemplateView

from core import audience as audience_module
from core.archive import TournamentArchived, lock_tournament
from core.concurrency import Stale, check_token, token_for
from core.forms.team_event import AddEventsForm, EditEventForm
from core.mixins import CapabilityRequiredMixin, archived_response, role_denied_message
from core.roles import Cap
from core.team_events import categories as cats
from core.team_events.models import SEAT_ROWS, TeamEvent
from core.team_events.service import (
    TeamEventError,
    TeamEventNeedsConfirmation,
    can_edit_event,
    change_lines,
    delete_team_event,
    discard_changes,
    discard_texts,
    event_can_publish,
    event_league_ids,
    save_team_event,
    save_team_events,
    scope_league_ids_of_data,
    scope_q,
    set_cancelled,
    still_seen_by,
    summarise,
    unschedulable_leagues,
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

    def event_queryset(self):
        return self.tournament.team_events.prefetch_related(
            "leagues", "teams__league", "staff_referees", "staff_users", "fields", *SEAT_ROWS
        )


def _archived(request, exc):
    return archived_response(request, exc.tournament)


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
    labels = {"": "Normal", "try": "Try to avoid", "avoid": "Avoid", "info": "Info only"}
    return {
        c.key: {
            "label": c.label,
            "colour": c.colour,
            "scheduling": c.default_scheduling,
            "schedulingLabel": labels.get(c.default_scheduling, "Normal"),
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

        return self.get_context_data(
            form=form,
            warnings=summarise(list(warnings)),
            warning_count=len(warnings),
            service_errors=list(errors),
            foreign_leagues=list(foreign),
            leagues_confirmed=leagues_ok,
            cancel_url=safe_next_url(self.request) or self.url("tournament:calendar"),
            next_url=safe_next_url(self.request) or "",
            plan_url=self.url("tournament:event_plan"),
            probe_url=self.url("tournament:event_probe"),
            edit=self.edit,
            category_info=_category_info(self.tournament),
            **extra,
            **mini_context(self.tournament, self.staff, **(mini or {})),
        )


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
        confirm = request.POST.get("confirm_overlaps") == "1"
        data = form.batch_data()
        touched = set()
        for item in form.items:
            one = data
            if item["team"]:
                one = {
                    **data,
                    "teams": [item["team"]],
                    "audience": audience_module.for_team(
                        data["audience"], item["team"].pk, item["team"].league.league_type
                    ),
                }
            touched |= scope_league_ids_of_data(self.tournament, one)
        foreign = unschedulable_leagues(
            self.staff, self.tournament, touched, editable=self.editable_leagues
        )
        leagues_ok = request.POST.get("confirm_leagues") == "1"
        if foreign and not leagues_ok:
            return self.render(form, status=400, foreign=foreign)
        items = [
            {
                **item,
                "name": item["name"],
                "tables": item["tables"] or list(form.cleaned_data.get("tables") or []),
            }
            for item in form.items
        ]
        try:
            created = save_team_events(self.tournament, data, items, confirm=confirm)
        except TournamentArchived as exc:
            return _archived(request, exc)
        except TeamEventNeedsConfirmation as exc:
            return self.render(
                form, status=400, warnings=exc.warnings, leagues_ok=leagues_ok and bool(foreign)
            )
        except TeamEventError as exc:
            return self.render(
                form, status=400, errors=exc.errors, leagues_ok=leagues_ok and bool(foreign)
            )
        messages.success(
            request,
            f"Added {len(created)} draft calendar item{'s' if len(created) != 1 else ''}. "
            "Publish them when they are final.",
        )
        return redirect(safe_next_url(request) or self.url("tournament:calendar"))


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
            "label": publish_state.STATE_LABELS[state],
            "publish_url": self.url("tournament:team_event_publish") + f"?event={event.pk}",
            "discard_url": self.url("tournament:team_event_discard", pk=event.pk),
        }
        if state == publish_state.CHANGED:
            changes = change_lines(event, tz)
            replaces, by = discard_texts(event, tz)
            moved = any(c.startswith("moved ") for c in changes)
            line.update(
                since=f"{event.updated_at.astimezone(tz):%a %H:%M}",
                changes=changes,
                still=(
                    f"{still_seen_by(event)} still see "
                    f"{parse_datetime(event.published_snapshot['start']).astimezone(tz):%H:%M}"
                    if moved
                    else ""
                ),
                replaces=replaces,
                by=by,
            )
        return line


class TeamEventUpdateView(_EventObjectMixin, _ScreenMixin, _EventAccessMixin, TemplateView):
    """The calendar item page in edit mode (P-C16', AUD-4, AUD-5 b): the same template and the
    same write path with one item, the event at its time, drawn in the small calendar where it is
    dragged and resized (its Day and From-to follow). The title's badge says what people see; the
    status line offers "Publish the change" and "Discard the change"."""

    edit = True
    required_caps = Cap.SCHEDULE_EDIT

    @property
    def form_title(self):
        return f"Edit calendar item: {self.event.name}"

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
            "audience": audience_module.effective(event),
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
        if eff is None:
            return {"text": "none", "rows": [], "at": []}
        return {
            "text": f"{reminders_describe._words(eff.befores, eff.fixed_times, tz)} · from "
            f"{reminders_describe._source(eff)}",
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
        lead = (
            f"{event.starts_at.astimezone(tz):%A %-d %B, %H:%M} \u00b7 {event.get_kind_display()}"
        )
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
            reminder_now=now["text"],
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

    def post(self, request, *args, **kwargs):
        form = self.get_form()
        if not form.is_valid():
            return self.render(form, status=400)
        confirm = request.POST.get("confirm_overlaps") == "1"
        data = form.service_data()
        # C-CAL-1: touching leagues the caller may not schedule asks for a confirmation first,
        # for the leagues the event had as well as those it gets.
        touched = scope_league_ids_of_data(self.tournament, data) | event_league_ids(self.event)
        foreign = unschedulable_leagues(
            self.staff, self.tournament, touched, editable=self.editable_leagues
        )
        leagues_ok = request.POST.get("confirm_leagues") == "1"
        if foreign and not leagues_ok:
            return self.render(form, status=400, foreign=foreign)
        try:
            event = save_team_event(self.tournament, data, event=self.event, confirm=confirm)
            if form.reminder_rows is not None:
                self.save_reminders(event, *form.reminder_rows)
        except TournamentArchived as exc:
            return _archived(request, exc)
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
        messages.success(request, f"Saved {event.name}.")
        return redirect(safe_next_url(request) or self.url("tournament:calendar"))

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
    """ "Discard the change": the working values go back to what people see (a red confirmation
    on the edit screen names each value). POST only; one audited write."""

    http_method_names = ["post", "options"]
    required_caps = Cap.SCHEDULE_EDIT

    def post(self, request, *args, **kwargs):
        try:
            words = discard_changes(self.tournament, self.event)
        except TournamentArchived as exc:
            return _archived(request, exc)
        except TeamEvent.DoesNotExist:
            raise Http404 from None
        if words:
            messages.success(request, f"Discarded the change: {', '.join(words)}.")
        else:
            messages.info(request, "There was no change to discard.")
        return redirect(self.url("tournament:team_event_edit", pk=self.event.pk))


# --- Cancel and delete -----------------------------------------------------------------


def _wants_json(request) -> bool:
    """The dialog's POST (``rcj.command``) asks for JSON; a plain form post still redirects."""
    return (
        request.headers.get("X-Requested-With") == "fetch"
        or request.content_type == "application/json"
    )


def _posted(request) -> dict:
    if request.content_type == "application/json":
        try:
            body = json.loads(request.body or b"{}")
        except ValueError:
            return {}
        return body if isinstance(body, dict) else {}
    return request.POST


class _EventConfirmView(_EventObjectMixin, _EventAccessMixin, TemplateView):
    """Cancel, delete and reinstate one calendar item. Without JavaScript: the confirmation page
    and a redirect. With it (the dialog of the edit page): a command with the four answers."""

    template_name = "team_events/confirm.html"
    heading = ""
    warning = ""
    submit_label = ""
    danger = False
    done_message = ""

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            event=self.event,
            heading=self.heading,
            warning=self.warning,
            submit_label=self.submit_label,
            danger=self.danger,
            foreign_leagues=self.foreign_leagues,
            cancel_url=self.url("tournament:team_event_list"),
        )
        return ctx

    @cached_property
    def foreign_leagues(self):
        """C-CAL-1: the leagues of this event whose schedule the caller may not edit."""
        return unschedulable_leagues(
            self.staff,
            self.tournament,
            event_league_ids(self.event),
            editable=self.editable_leagues,
        )

    def apply(self):
        raise NotImplementedError

    def state(self) -> dict:
        event = TeamEvent.objects.filter(pk=self.event.pk, tournament=self.tournament).first()
        status_html = ""
        if event is not None:
            self.event = event
            status_html = render_to_string(
                "team_events/_publication_status.html",
                {"event": event, "status_line": self.status_line()},
                request=self.request,
            )
        return {
            "status_html": status_html,
            "item": None
            if event is None
            else {
                "id": event.pk,
                "status": event.status,
                "cancelled": event.status == "cancelled",
                "publish_state": event.publish_state,
                "token": token_for(event),
            },
            "removed": event is None,
            "next": self.url("tournament:calendar"),
        }

    def command(self, request):
        """The four answers: 200 {ok, message, state}; 409 needs_confirm (a league you may not
        edit); 423 archived; 404."""
        posted = _posted(request)
        asked = posted.get("confirm")  # what rcj.command sends back: the confirm the server gave
        confirmed = posted.get("confirm_leagues") or (
            isinstance(asked, dict) and asked.get("leagues")
        )
        if self.foreign_leagues and not confirmed:
            names = ", ".join(league.abbrev for league in self.foreign_leagues)
            return JsonResponse(
                {
                    "needs_confirm": True,
                    "warnings": [
                        {
                            "kind": "leagues",
                            "level": "red",
                            "text": f"This calendar item touches {names}, whose schedule you may not edit.",
                        }
                    ],
                    "confirm": {"leagues": True},
                },
                status=409,
            )
        name = self.event.name
        try:
            with transaction.atomic():
                lock_tournament(self.tournament.pk)
                current = TeamEvent.objects.get(pk=self.event.pk, tournament=self.tournament)
                check_token(current, _posted(request).get("token"))
                self.apply()
        except Stale as exc:
            return JsonResponse(
                {"stale": True, "message": str(exc), "state": self.state()}, status=409
            )
        except TournamentArchived:
            return archived_response(request, self.tournament)
        except TeamEvent.DoesNotExist:
            return JsonResponse(
                {"error": "That calendar item is gone.", "errors": ["That calendar item is gone."]},
                status=404,
            )
        message = self.done_message.format(name=name)
        state = self.state()
        if state["removed"]:
            messages.success(
                request, message
            )  # Delete lands on the calendar; others toast in place.
        return JsonResponse({"ok": True, "message": message, "state": state})

    def post(self, request, *args, **kwargs):
        if _wants_json(request):
            return self.command(request)
        if self.foreign_leagues and request.POST.get("confirm_leagues") != "1":
            context = self.get_context_data(leagues_unconfirmed=True)
            return self.render_to_response(context, status=400)
        try:
            self.apply()
        except TournamentArchived as exc:
            return _archived(request, exc)
        except TeamEvent.DoesNotExist:
            raise Http404 from None
        return redirect(self.url("tournament:team_event_list"))


CANCEL_WARNING = (
    "A cancelled calendar item stays on the calendar and on the team's schedule as cancelled, and it "
    "stops blocking the teams' time and its field. You can reinstate it on this page."
)
REINSTATE_WARNING = (
    "The calendar item is scheduled again and blocks the teams' time and its field again."
)
DELETE_WARNING = (
    "The calendar item disappears for good (the change stays in the Activity log). If it was "
    "published to teams or the public, the people who were told about it and have schedule "
    'change notices on get a "No longer on your schedule" notice (drafts, lunch and '
    "Avoid calendar items tell nobody). If they have seen it, cancel it instead: it then stays "
    "on the schedule as cancelled."
)


class TeamEventCancelView(_EventConfirmView):
    heading = "Cancel this calendar item"
    warning = CANCEL_WARNING
    submit_label = "Cancel the calendar item"
    done_message = "Cancelled {name}."

    def apply(self):
        set_cancelled(self.tournament, self.event, cancelled=True)


class TeamEventReinstateView(_EventConfirmView):
    """Puts a cancelled calendar item back (``set_cancelled(cancelled=False)``, the path the edit
    form's status choice used). POST only: reinstating needs no confirmation page."""

    http_method_names = ["post", "options"]
    heading = "Reinstate this calendar item"
    warning = REINSTATE_WARNING
    submit_label = "Reinstate the calendar item"
    done_message = "Reinstated {name}."

    def apply(self):
        set_cancelled(self.tournament, self.event, cancelled=False)

    def post(self, request, *args, **kwargs):
        if _wants_json(request):
            return self.command(request)
        if self.foreign_leagues and request.POST.get("confirm_leagues") != "1":
            return self.render_to_response(
                self.get_context_data(leagues_unconfirmed=True), status=400
            )
        try:
            self.apply()
        except TournamentArchived as exc:
            return _archived(request, exc)
        except TeamEvent.DoesNotExist:
            raise Http404 from None
        return redirect(self.url("tournament:team_event_edit", pk=self.event.pk))


class TeamEventDeleteView(_EventConfirmView):
    heading = "Delete this calendar item"
    warning = DELETE_WARNING
    submit_label = "Delete the calendar item"
    danger = True
    done_message = "Deleted {name}. The change is in the Activity log."

    def apply(self):
        delete_team_event(self.tournament, self.event)


# --- Publish ---------------------------------------------------------------------------


class TeamEventPublishView(_EventAccessMixin, View):
    """The old publish page is the calendar's publish pop-up now (P-P4): this URL redirects to
    ``calendar/?publish=event:<pk>,...`` with the events it used to list preselected. The scope is
    every unpublished event the caller may edit, narrowed by ``?event=``, ``?series=`` or
    ``?league=``. It publishes nothing itself, so an old bookmark or form post is harmless."""

    http_method_names = ["get", "post", "head", "options"]
    required_caps = Cap.SCHEDULE_EDIT

    def scope_events(self):
        events = self.event_queryset()
        data = self.request.GET if self.request.method != "POST" else self.request.POST
        series, league, one = data.get("series"), data.get("league"), data.get("event")
        if one and one.isdigit():  # the edit screen's "Publish the change"
            events = events.filter(pk=int(one))
        if series:
            events = events.filter(series=series)
        league_row = self.tournament.leagues.filter(pk=league).first() if league else None
        if league_row is not None:
            events = events.filter(scope_q(league=league_row)).distinct()
        # Publishing in bulk stays with the caller's own leagues, even though one event at a
        # time may be edited across leagues (with a confirmation): a host publishes any draft,
        # anyone else the drafts that touch a league they schedule.
        mine = {league.pk for league in self.editable_leagues}
        return [
            e
            for e in events.order_by("starts_at", "pk")
            if e.publish_state != "published"
            and event_can_publish(e)
            and self.can_edit(e)
            and (self.is_host or event_league_ids(e) & mine)
        ]

    def plain_scope(self, request):
        """The same tournament and league gates as the calendar's publish API."""
        from soccer.models import Match

        events = self.scope_events()
        matches = []
        if "items" in request.GET:
            keys = request.GET["items"].split(",")
            event_ids = {
                int(key[6:]) for key in keys if key.startswith("event:") and key[6:].isdigit()
            }
            match_ids = {
                int(key[6:]) for key in keys if key.startswith("match:") and key[6:].isdigit()
            }
            events = [event for event in events if event.pk in event_ids]
            matches = [
                match
                for match in Match.objects.filter(
                    pk__in=match_ids, stage__league__tournament=self.tournament, is_bye=False
                ).select_related("stage__league")
                if Cap.SCHEDULE_EDIT in self.staff.caps(match.stage.league)
            ]
        return events, matches

    def plain_page(self, request, *, status=200, error=""):
        events, matches = self.plain_scope(request)
        return render(
            request,
            "team_events/publish_fallback.html",
            {
                "tournament": self.tournament,
                "events": events,
                "matches": matches,
                "error": error,
                "cancel_url": self.url("tournament:calendar"),
            },
            status=status,
        )

    def get(self, request, *args, **kwargs):
        if request.GET.get("plain") == "1":
            return self.plain_page(request)
        keys = ",".join(f"event:{e.pk}" for e in self.scope_events()[:500])
        target = self.url("tournament:calendar")
        return redirect(target + (f"?publish={keys}" if keys else ""))

    def post(self, request, *args, **kwargs):
        if request.GET.get("plain") != "1":
            return self.get(request, *args, **kwargs)
        event_ids = {int(value) for value in request.POST.getlist("ids") if value.isdigit()}
        match_ids = {int(value) for value in request.POST.getlist("match_ids") if value.isdigit()}
        try:
            from core.publish import notice as publish_notice
            from core.team_events.service import publish_events
            from soccer import publishing

            with transaction.atomic():
                lock_tournament(self.tournament.pk)
                events, matches = self.plain_scope(request)
                events = [event for event in events if event.pk in event_ids]
                matches = [match for match in matches if match.pk in match_ids]
                if {e.pk for e in events} != event_ids or {m.pk for m in matches} != match_ids:
                    return self.plain_page(
                        request,
                        status=409,
                        error="The selection changed or is no longer available. Nothing was published.",
                    )
                for event in events:
                    check_token(event, request.POST.get(f"event_token_{event.pk}"))
                for match in matches:
                    check_token(match, request.POST.get(f"match_token_{match.pk}"))
                match_result = (
                    publishing.set_visibility(
                        self.tournament, match_ids, publishing.PUBLISH, actor=request.user
                    )
                    if matches
                    else None
                )
                changed = publish_events(self.tournament, events)
                if changed or (match_result and match_result.changed):
                    publish_notice.apply(
                        self.tournament,
                        publish_notice.BATCH,
                        list(match_ids),
                        event_pks=[e.pk for e in changed],
                    )
        except Stale as exc:
            return self.plain_page(request, status=409, error=str(exc))
        except TournamentArchived as exc:
            return _archived(request, exc)
        except TeamEventError as exc:
            return self.plain_page(request, status=400, error=" ".join(exc.errors))
        text = f"Published {len(changed)} calendar item(s) and {match_result.changed if match_result else 0} match(es)."
        if match_result and match_result.skipped:
            text += " Skipped: " + "; ".join(match_result.skipped[:6]) + "."
        messages.success(request, text)
        return redirect(self.url("tournament:calendar"))


# --- Event categories (P-C2, AUD-2 a) ---------------------------------------------------


def _posted_needs(post, label_name, count_name):
    """The ``(label, count)`` rows of one category's People needed cell; ``None`` when the
    cell was not on the page (a built-in category without one keeps its needs)."""
    if label_name not in post:
        return None
    return list(zip(post.getlist(label_name), post.getlist(count_name), strict=False))


def _reminder_text(rule) -> str:
    from core.notifications import reminders

    if rule is None or not rule.reminders:
        return ""
    befores = [e["before"] for e in rule.reminders if "before" in e]
    text = ", ".join(reminders.describe(m) for m in sorted(befores, reverse=True))
    if any("at" in e for e in rule.reminders):
        text = (text + " + fixed times").lstrip(" +")
    return text + " before" if befores else text


class EventCategoriesView(_EventAccessMixin, TemplateView):
    """Calendar -> Event categories: one table of every category with its defaults. Everyone who
    sees the calendar reads it; hosts edit it (a category is tournament-local)."""

    template_name = "team_events/categories.html"
    required_caps = {"GET": Cap.SCHEDULE_VIEW, "POST": Cap.TOURNAMENT_SETTINGS}

    def rows(self):
        from core.notifications.models import ReminderRule

        counts = cats.item_counts(self.tournament)
        rules = {
            r.category: r
            for r in ReminderRule.objects.filter(
                tournament=self.tournament, discipline="", league=None, team=None, item_key=""
            )
        }
        movable = [
            c for c in cats.categories_of(self.tournament, for_events=True) if c.pk is not None
        ]
        return [
            {
                "c": c,
                "count": counts.get(c.key, 0),
                # Where the items of this category can go: the Delete dialog's "Move them to".
                "others_json": json.dumps([[o.pk, o.label] for o in movable if o.pk != c.pk]),
                "reminders": _reminder_text(rules.get(c.key)),
                "has_rule": c.key in rules,
                "deletable": not c.built_in and c.pk is not None,
            }
            # Built-in categories first, then the tournament's own (the add row sits above both).
            for c in sorted(cats.categories_of(self.tournament), key=lambda c: not c.built_in)
        ]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            rows=kwargs.get("rows") or self.rows(),
            who_values=cats.WHO_VALUES,
            scheduling_choices=cats.SCHEDULING_CHOICES,
            can_edit=self.is_host and not self.tournament.is_archived,
            error=kwargs.get("error", ""),
            new=kwargs.get("new", {}),
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if self.tournament.is_archived:
            return archived_response(request, self.tournament)
        post = request.POST
        cats.ensure(self.tournament)  # a write: only this POST stores a missing seed
        try:
            with transaction.atomic():
                for row in cats.categories_of(self.tournament):
                    if f"label_{row.pk}" not in post:
                        continue
                    cats.update_category(
                        row,
                        label=post.get(f"label_{row.pk}", ""),
                        colour=""
                        if post.get(f"auto_{row.pk}")
                        else post.get(f"colour_{row.pk}", ""),
                        who=post.getlist(f"who_{row.pk}"),
                        scheduling=post.get(f"scheduling_{row.pk}", ""),
                        public=post.get(f"public_{row.pk}") == "1",
                        needs=_posted_needs(post, f"need_label_{row.pk}", f"need_count_{row.pk}"),
                    )
                if post.get("new_label", "").strip():
                    cats.add_category(
                        self.tournament,
                        post["new_label"],
                        colour="" if post.get("new_auto") else post.get("new_colour", ""),
                        who=post.getlist("new_who"),
                        scheduling=post.get("new_scheduling", ""),
                        public=post.get("new_public") == "1",
                        needs=_posted_needs(post, "new_need_label", "new_need_count") or (),
                    )
        except cats.CategoryError as exc:
            rows = self.rows()
            for row in rows:  # the People needed cells as typed, not as stored
                typed = _posted_needs(
                    post, f"need_label_{row['c'].pk}", f"need_count_{row['c'].pk}"
                )
                if typed is not None:
                    row["c"].needs = [
                        {"label": label, "count": count}
                        for label, count in typed
                        if label.strip() or count.strip()
                    ]
            return self.render_to_response(
                self.get_context_data(error=str(exc), new=post, rows=rows), status=400
            )
        messages.success(request, "Saved the calendar item categories.")
        return redirect(self.url("tournament:event_categories"))


class EventCategoryDeleteView(_EventAccessMixin, TemplateView):
    """The red confirmation: an unused category goes at once; with items it asks where they go."""

    template_name = "team_events/category_delete.html"
    required_caps = {"GET": Cap.TOURNAMENT_SETTINGS, "POST": Cap.TOURNAMENT_SETTINGS}

    @cached_property
    def category(self):
        return get_object_or_404(
            self.tournament.event_categories.all(), pk=self.kwargs["pk"], built_in=False
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        events = cats.events_in(self.tournament, self.category.key)
        ctx.update(
            category=self.category,
            events=events,
            others=[
                c
                for c in cats.categories_of(self.tournament, for_events=True)
                if c.pk != self.category.pk
            ],
            error=kwargs.get("error", ""),
            cancel_url=self.url("tournament:event_categories"),
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if self.tournament.is_archived:
            return archived_response(request, self.tournament)
        move_to = None
        if request.POST.get("move_to"):
            move_to = self.tournament.event_categories.filter(pk=request.POST["move_to"]).first()
        try:
            moved = cats.delete_category(self.category, move_to=move_to)
        except cats.CategoryError as exc:
            return self.render_to_response(self.get_context_data(error=str(exc)), status=400)
        messages.success(
            request,
            f"Deleted {self.category.label}"
            + (
                f"; moved {moved} calendar item{'s' if moved != 1 else ''} to {move_to.label}."
                if moved
                else "."
            ),
        )
        return redirect(self.url("tournament:event_categories"))
