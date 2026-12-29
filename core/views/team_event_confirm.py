"""Cancel, reinstate and delete one calendar item: the confirmation page, or the edit
page dialog's command (#435)."""

import json
from functools import cached_property

from django.contrib import messages
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import redirect
from django.template.loader import render_to_string
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.generic import TemplateView

from core.archive import lock_tournament
from core.concurrency import Stale, check_token, page_submitted, token_for
from core.team_events.categories import shown_label
from core.team_events.models import TeamEvent
from core.team_events.service import (
    event_league_ids,
    unschedulable_leagues,
)
from core.team_events.writes import (
    delete_team_event,
    set_cancelled,
)
from core.views.team_event import (
    CANCEL_WARNING,
    DELETE_WARNING,
    REINSTATE_WARNING,
    _EventAccessMixin,
    _EventObjectMixin,
)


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
    #: ``submit_label`` for an item that touches leagues the caller may not schedule.
    anyway_label = ""
    danger = False
    done_message = ""

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            event=self.event,
            heading=self.heading,
            token=self.request.POST.get("token", token_for(self.event)),
            warning=self.warning,
            submit_label=self.submit_label,
            anyway_label=self.anyway_label,
            danger=self.danger,
            kind_label=shown_label(self.event),
            foreign_leagues=self.foreign_leagues,
            foreign_names=", ".join(league.abbrev for league in self.foreign_leagues),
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

    def apply_if_current(self, posted):
        with transaction.atomic():
            lock_tournament(self.tournament.pk)
            current = TeamEvent.objects.get(pk=self.event.pk, tournament=self.tournament)
            if _wants_json(self.request) or page_submitted(posted):
                check_token(current, posted.get("token"))
            self.event = current
            self.apply()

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
                            "text": _(
                                "This calendar item touches %(leagues)s, whose schedule you may "
                                "not edit."
                            )
                            % {"leagues": names},
                        }
                    ],
                    "confirm": {"leagues": True},
                },
                status=409,
            )
        name = self.event.name
        try:
            self.apply_if_current(posted)
        except Stale as exc:
            return JsonResponse(
                {"stale": True, "message": str(exc), "state": self.state()}, status=409
            )
        except TeamEvent.DoesNotExist:
            text = _("That calendar item is gone.")
            return JsonResponse({"error": text, "errors": [text]}, status=404)
        message = self.done_message.format(name=name)
        state = self.state()
        if state["removed"]:
            messages.success(
                request, message
            )  # Delete lands on the calendar; others toast in place.
        return JsonResponse({"ok": True, "message": message, "state": state})

    def success_url(self):
        return self.url("tournament:team_event_list")

    def post(self, request, *args, **kwargs):
        if _wants_json(request):
            return self.command(request)
        if self.foreign_leagues and request.POST.get("confirm_leagues") != "1":
            context = self.get_context_data(leagues_unconfirmed=True)
            return self.render_to_response(context, status=400)
        try:
            self.apply_if_current(request.POST)
        except Stale as exc:
            return self.render_to_response(self.get_context_data(stale=str(exc)), status=409)
        except TeamEvent.DoesNotExist:
            raise Http404 from None
        return redirect(self.success_url())


class TeamEventCancelView(_EventConfirmView):
    heading = gettext_lazy("Cancel this calendar item")
    warning = CANCEL_WARNING
    submit_label = gettext_lazy("Cancel the calendar item")
    anyway_label = gettext_lazy("Cancel the calendar item anyway")
    done_message = gettext_lazy("Cancelled {name}.")

    def apply(self):
        set_cancelled(self.tournament, self.event, cancelled=True)


class TeamEventReinstateView(_EventConfirmView):
    """Puts a cancelled calendar item back (``set_cancelled(cancelled=False)``, the path the edit
    form's status choice used). POST only: reinstating needs no confirmation page."""

    http_method_names = ["post", "options"]
    heading = gettext_lazy("Reinstate this calendar item")
    warning = REINSTATE_WARNING
    submit_label = gettext_lazy("Reinstate the calendar item")
    anyway_label = gettext_lazy("Reinstate the calendar item anyway")
    done_message = gettext_lazy("Reinstated {name}.")

    def apply(self):
        set_cancelled(self.tournament, self.event, cancelled=False)

    def success_url(self):
        return self.url("tournament:team_event_edit", pk=self.event.pk)


class TeamEventDeleteView(_EventConfirmView):
    heading = gettext_lazy("Delete this calendar item")
    warning = DELETE_WARNING
    submit_label = gettext_lazy("Delete the calendar item")
    anyway_label = gettext_lazy("Delete the calendar item anyway")
    danger = True
    done_message = gettext_lazy("Deleted {name}. The change is in the Activity log.")

    def apply(self):
        delete_team_event(self.tournament, self.event)
