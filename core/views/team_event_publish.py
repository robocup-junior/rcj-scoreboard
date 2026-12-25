"""Publishing calendar items without the calendar's pop-up: the page for a browser without
JavaScript, and "Unpublish" on the calendar item page."""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View

from core.archive import lock_tournament
from core.concurrency import Stale, check_token
from core.ids import parse_pk, parse_pks
from core.models import TeamEvent
from core.publish import state as publish_state
from core.publish.selection import (
    may_publish,
    parse_items,
    publish_selection,
    publishable,
    unpublished,
)
from core.roles import Cap
from core.team_events.service import TeamEventError
from core.team_events.writes import location_warning, publish_events
from core.views.team_event import _EventAccessMixin, _EventObjectMixin


class TeamEventPublishView(_EventAccessMixin, View):
    """Redirects to the calendar's publish pop-up (``calendar/?publish=event:<pk>,...``) with the
    items waiting for Publish that the caller may publish, or the one ``?event=`` names.
    ``?plain=1`` is the page without JavaScript, which publishes the matches and items of
    ``?items=match:1,event:2``; without ``items``, every waiting calendar item."""

    http_method_names = ["get", "post", "head", "options"]
    required_caps = Cap.SCHEDULE_EDIT

    def selection(self):
        """``(matches, events)`` that the query string names and the caller may publish."""
        query = self.request.GET
        match_ids, event_ids = [], None
        if "items" in query:
            match_ids, event_ids = parse_items(query["items"].split(","))
        elif (one := parse_pk(query.get("event"))) is not None:
            event_ids = [one]
        matches, events = publishable(self.staff, self.tournament, match_ids, event_ids)
        return [match for match in matches if not match.is_bye], unpublished(events)

    def plain_page(self, request, *, status=200, error=""):
        matches, events = self.selection()
        return render(
            request,
            "team_events/publish_fallback.html",
            {
                "tournament": self.tournament,
                "events": events,
                "matches": matches,
                "error": error,
                "stale": status == 409,
                # Published anyway; the button says so.
                "location_warnings": [w for e in events if (w := location_warning(e))],
                "cancel_url": self.url("tournament:calendar"),
            },
            status=status,
        )

    def get(self, request, *args, **kwargs):
        if request.GET.get("plain") == "1":
            return self.plain_page(request)
        _matches, events = self.selection()
        keys = ",".join(f"event:{e.pk}" for e in events[:500])
        target = self.url("tournament:calendar")
        return redirect(target + (f"?publish={keys}" if keys else ""))

    def post(self, request, *args, **kwargs):
        if request.GET.get("plain") != "1":
            return self.get(request, *args, **kwargs)
        posted = {
            "match": set(parse_pks(request.POST.getlist("match_ids"))),
            "event": set(parse_pks(request.POST.getlist("ids"))),
        }
        try:
            with transaction.atomic():
                lock_tournament(self.tournament.pk)
                matches, events = self.selection()
                matches = [match for match in matches if match.pk in posted["match"]]
                events = [event for event in events if event.pk in posted["event"]]
                if len(matches) != len(posted["match"]) or len(events) != len(posted["event"]):
                    return self.plain_page(
                        request,
                        status=409,
                        error="The selection changed or is no longer available. Nothing was published.",
                    )
                done = publish_selection(
                    self.tournament,
                    matches,
                    events,
                    publish_state.PUBLISH,
                    tokens={
                        f"{kind}:{pk}": request.POST.get(f"{kind}_token_{pk}")
                        for kind, pks in posted.items()
                        for pk in pks
                    },
                    actor=request.user,
                )
        except Stale as exc:
            return self.plain_page(request, status=409, error=str(exc))
        except TeamEventError as exc:
            return self.plain_page(request, status=400, error=" ".join(exc.errors))
        text = f"Published {len(done.events)} calendar item(s) and {done.matches} match(es)."
        if done.skipped:
            text += " Skipped: " + "; ".join(done.skipped[:6]) + "."
        messages.success(request, text)
        return redirect(self.url("tournament:calendar"))


class TeamEventTakeBackView(_EventObjectMixin, _EventAccessMixin, View):
    """ "Unpublish" on the calendar item page: a published item becomes not published again;
    teams and the public no longer see it and its published version is dropped (the calendar's
    "Unpublish the selected" for one item). POST only, with the item's token from the page,
    so a stale page does not unpublish a version published after it loaded; tells nobody."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        if not may_publish(self.staff, self.event, self.editable_leagues):
            raise PermissionDenied("Only the organizers of its leagues can unpublish it.")
        page = redirect(self.url("tournament:team_event_edit", pk=self.event.pk))
        try:
            with transaction.atomic():
                lock_tournament(self.tournament.pk)
                event = get_object_or_404(TeamEvent, pk=self.event.pk)
                check_token(event, request.POST.get("token"))
                done = publish_events(self.tournament, [event], publish_state.UNPUBLISH)
        except Stale as exc:
            messages.error(request, str(exc))
            return page
        if done:
            messages.success(
                request,
                f"Unpublished {event.name}: teams and the public no longer see it.",
            )
        else:
            messages.info(request, f"{event.name} was not published.")
        return page
