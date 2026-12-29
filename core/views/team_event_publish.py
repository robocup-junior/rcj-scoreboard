"""The old calendar-item publish page: a redirect to the calendar's publish pop-up, and its
no-JavaScript fallback (#435, P-P4); "Unpublish" on the calendar item page."""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext as _
from django.views import View

from core.archive import lock_tournament
from core.concurrency import Stale, check_token, check_tokens
from core.ids import parse_pk
from core.models import TeamEvent
from core.roles import Cap
from core.team_events.display import scope_q
from core.team_events.service import (
    TeamEventError,
)
from core.team_events.writes import (
    event_can_publish,
    location_warning,
    publish_events,
)
from core.views.team_event import _EventAccessMixin, _EventObjectMixin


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
        if (one_pk := parse_pk(one)) is not None:  # the edit screen's "Publish the change"
            events = events.filter(pk=one_pk)
        if series:
            events = events.filter(series=series)
        league_pk = parse_pk(league)
        league_row = self.tournament.leagues.filter(pk=league_pk).first() if league_pk else None
        if league_row is not None:
            events = events.filter(scope_q(league=league_row)).distinct()
        # Publishing in bulk stays with the caller's own leagues (``may_publish``).
        return [
            e
            for e in events.order_by("starts_at", "pk")
            if e.publish_state != "published"
            and event_can_publish(e)
            and self.can_edit(e)
            and self.may_publish(e)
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
                "stale": status == 409,
                # Published anyway; the button says so (PB-01).
                "location_warnings": [w for e in events if (w := location_warning(e))],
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
            from core.team_events.writes import publish_events
            from soccer.publish import matches as publishing

            with transaction.atomic():
                lock_tournament(self.tournament.pk)
                events, matches = self.plain_scope(request)
                events = [event for event in events if event.pk in event_ids]
                matches = [match for match in matches if match.pk in match_ids]
                if {e.pk for e in events} != event_ids or {m.pk for m in matches} != match_ids:
                    return self.plain_page(
                        request,
                        status=409,
                        error=_(
                            "The selection changed or is no longer available. Nothing was "
                            "published."
                        ),
                    )
                check_tokens(
                    (item, request.POST.get(f"{kind}_token_{item.pk}"))
                    for kind, rows in (("event", events), ("match", matches))
                    for item in rows
                )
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
        except TeamEventError as exc:
            return self.plain_page(request, status=400, error=" ".join(exc.errors))
        text = _("Published %(items)s calendar item(s) and %(matches)s match(es).") % {
            "items": len(changed),
            "matches": match_result.changed if match_result else 0,
        }
        if match_result and match_result.skipped:
            skipped = "; ".join(match_result.skipped[:6])
            text += " " + _("Skipped: %(items)s.") % {"items": skipped}
        messages.success(request, text)
        return redirect(self.url("tournament:calendar"))


class TeamEventTakeBackView(_EventObjectMixin, _EventAccessMixin, View):
    """ "Unpublish" on the calendar item page: a published item becomes not published again;
    teams and the public no longer see it and its published version is dropped (the calendar's
    "Unpublish the selected" for one item). POST only, with the item's token from the page,
    so a stale page does not unpublish a version published after it loaded; tells nobody."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        if not self.may_publish(self.event):
            raise PermissionDenied(_("Only the organizers of its leagues can unpublish it."))
        page = redirect(self.url("tournament:team_event_edit", pk=self.event.pk))
        try:
            with transaction.atomic():
                lock_tournament(self.tournament.pk)
                event = get_object_or_404(TeamEvent, pk=self.event.pk)
                check_token(event, request.POST.get("token"))
                done = publish_events(self.tournament, [event], "unpublish")
        except Stale as exc:
            messages.error(request, str(exc))
            return page
        if done:
            messages.success(
                request,
                _("Unpublished %(name)s: teams and the public no longer see it.")
                % {"name": event.name},
            )
        else:
            messages.info(request, _("%(name)s was not published.") % {"name": event.name})
        return page
