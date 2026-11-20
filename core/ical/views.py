"""The token-gated feed and the export links page (#411)."""

from __future__ import annotations

import hashlib
import re
from datetime import timedelta
from functools import cached_property

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils.timezone import now
from django.views import View
from django.views.decorators.http import require_safe
from django.views.generic import TemplateView
from django_ratelimit.core import is_ratelimited
from django_ratelimit.decorators import ratelimit

from core.archive import TournamentArchived, lock_tournament
from core.archive_views import TournamentLockedPostMixin
from core.ical import links
from core.ical.export import ExportRequest, build_calendar, etag_for, uid_host
from core.ical.providers import collect_items
from core.ical_models import CalendarExportLink
from core.mixins import (
    CapabilityRequiredMixin,
    LoginRequiredVisibleMixin,
    archived_response,
    role_denied_message,
)
from core.models_people import Person
from core.ratelimit import client_ip
from core.roles import Cap
from core.scopes import staff_snapshot
from core.team_contacts import linked_teams

#: Scopes the feed builder serves. Team and referee feeds are enabled with their own pages.
SERVED_SCOPES = frozenset({"event", "league", "team", "referee"})
#: Scopes managed from the tournament links page (the others are held by their own people).
STAFF_SCOPES = frozenset({"event", "league"})
#: Public-facing links a host may rotate or revoke from the links page.
MANAGED_SCOPES = frozenset({"event", "league", "team"})
NEW_LINK_WARNING = (
    "Everyone subscribed to the old link stops getting updates until they add the new one."
)
TOKEN_RATE = "120/h"  # generous for a calendar app that polls every 15 minutes
ADDRESS_RATE = "600/h"  # bounds the lookups an unauthenticated flood can cause
BODY_CACHE_SECONDS = 60
LAST_USED_EVERY = timedelta(hours=1)
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")


def _scope_label(link) -> str:
    if link.scope == "league":
        return link.league.name
    if link.scope == "team":
        return link.team.name
    if link.scope == "referee":
        return "My matches"
    return "Whole tournament" if link.scope == "event" else link.get_scope_display()


def build_body(link, *, current) -> bytes:
    """The feed body for ``link``, from the 60-second cache when it is warm."""
    digest = hashlib.sha256(link.token.encode()).hexdigest()[:16]
    key = f"ical-body:{link.pk}:{digest}"
    body = cache.get(key)
    if body is None:
        tournament = link.tournament
        if link.scope == "league":
            leagues = [link.league]
        elif link.scope == "team":
            leagues = [link.team.league]
        else:
            leagues = list(tournament.leagues.all())
        request = ExportRequest(
            tournament=tournament,
            scope=link.scope,
            leagues=leagues,
            team=link.team,
            referee=link.referee,
            now=current,
        )
        body = build_calendar(
            collect_items(request),
            name=f"{tournament.name} - {_scope_label(link)}",
            timezone=tournament.timezone,
            host=uid_host(),
            now=current,
        )
        cache.set(key, body, BODY_CACHE_SECONDS)
    return body


def _limited(retry_after: int = 3600) -> HttpResponse:
    response = HttpResponse("Too many requests.", status=429, content_type="text/plain")
    response["Retry-After"] = str(retry_after)
    return response


@require_safe
@ratelimit(key=client_ip, rate=ADDRESS_RATE, method=["GET", "HEAD"], block=False)
def feed(request, token):
    """``/ical/<token>.ics``. An unknown, malformed or revoked token is the same 404."""
    if getattr(request, "limited", False):
        return _limited()
    link = None
    if _TOKEN.fullmatch(token):
        link = (
            CalendarExportLink.objects.filter(token=token, revoked_at__isnull=True)
            .select_related("tournament", "league", "team__league", "referee")
            .first()
        )
    if link is None or link.scope not in SERVED_SCOPES:
        raise Http404
    if is_ratelimited(
        request,
        group="ical-token",
        key=lambda group, req: f"tok:{token}",
        rate=TOKEN_RATE,
        method=["GET", "HEAD"],
        increment=True,
    ):
        return _limited()
    current = now()
    body = build_body(link, current=current)
    if not link.tournament.is_archived and (
        link.last_used_at is None or link.last_used_at < current - LAST_USED_EVERY
    ):
        CalendarExportLink.objects.filter(pk=link.pk).filter(
            Q(last_used_at__isnull=True) | Q(last_used_at__lt=current - LAST_USED_EVERY)
        ).update(last_used_at=current)
    etag = etag_for(body)
    if request.headers.get("If-None-Match") == etag:
        response = HttpResponse(status=304)
    else:
        response = HttpResponse(body, content_type="text/calendar; charset=utf-8")
        response["Content-Disposition"] = 'inline; filename="calendar.ics"'
    response["ETag"] = etag
    response["Cache-Control"] = "private, max-age=300"
    return response


# --- the links page ------------------------------------------------------------------------


class _LinksAccess(CapabilityRequiredMixin):
    required_caps = Cap.SCHEDULE_VIEW

    @cached_property
    def is_host(self) -> bool:
        return Cap.TOURNAMENT_SETTINGS in self.staff.caps()

    @cached_property
    def viewable_leagues(self):
        return [
            league
            for league in self.tournament.leagues.all()
            if Cap.SCHEDULE_VIEW in self.staff.caps(league)
        ]


class ICalLinksView(_LinksAccess, TemplateView):
    template_name = "ical/links.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        active = {
            (link.scope, link.league_id): link
            for link in CalendarExportLink.objects.filter(
                tournament=self.tournament, scope__in=STAFF_SCOPES, revoked_at__isnull=True
            )
        }
        rows = []
        if self.is_host:
            rows.append(self._row("event", None, "Whole tournament", active.get(("event", None))))
        for league in self.viewable_leagues:
            rows.append(
                self._row(
                    "league",
                    league,
                    f"{league.name} ({league.abbrev})",
                    active.get(("league", league.pk)),
                )
            )
        ctx["rows"] = rows
        ctx["is_host"] = self.is_host
        if self.is_host:
            ctx["team_links"] = [
                {"link": link, "url": links.feed_url(link, self.request)}
                for link in CalendarExportLink.objects.filter(
                    tournament=self.tournament, scope="team", revoked_at__isnull=True
                )
                .select_related("team__league")
                .order_by("team__league__order", "team__name")
            ]
        return ctx

    def _row(self, scope, league, label, link):
        url = links.feed_url(link, self.request) if link else ""
        return {
            "scope": scope,
            "league": league,
            "label": label,
            "link": link,
            # Rotating or revoking a link people subscribed to is for hosts only (D-V3-8).
            "manage": self.is_host,
            "url": url,
            "webcal": links.webcal_url(url) if url else "",
        }


class _LinkAction(TournamentLockedPostMixin, _LinksAccess, View):
    """POST only. Page gate ``schedule.view``; the target decides who may act."""

    http_method_names = ["post"]

    def done(self, message):
        messages.success(self.request, message)
        return redirect(self.url("tournament:ical_links"))


class ICalLinkCreateView(_LinkAction):
    def post(self, request, *args, **kwargs):
        scope = request.POST.get("scope")
        league = None
        if scope == "league":
            league = next(
                (lg for lg in self.viewable_leagues if str(lg.pk) == request.POST.get("league")),
                None,
            )
            if league is None:
                messages.error(request, "Choose one of your leagues.")
                return redirect(self.url("tournament:ical_links"))
        elif scope == "event":
            if not self.is_host:
                raise PermissionDenied(role_denied_message("organizers", self.tournament))
        else:
            messages.error(request, "Choose what the link is for.")
            return redirect(self.url("tournament:ical_links"))
        _link, created = links.get_or_create_link(
            self.tournament, scope, league=league, actor=request.user
        )
        return self.done("Calendar link created." if created else "That link already exists.")


class _ObjectAction(_LinkAction):
    """Rotate and revoke: tournament hosts only (decision D-V3-8, 2026-11-05). These links are
    public-facing (league, team and whole-event feeds): subscribers lose the old one, so it is
    never done by accident or by a schedule editor. A referee's own link is rotated from
    their My matches page, not here."""

    required_caps = Cap.TOURNAMENT_SETTINGS

    @cached_property
    def link(self):
        return get_object_or_404(
            CalendarExportLink.objects.select_related("league", "team"),
            pk=self.kwargs["pk"],
            tournament=self.tournament,
            scope__in=MANAGED_SCOPES,
            revoked_at__isnull=True,
        )

    def permission_denied_message(self) -> str:
        return role_denied_message("organizers", self.tournament)


class ICalLinkRotateView(_ObjectAction):
    def post(self, request, *args, **kwargs):
        links.rotate_link(self.link)
        return self.done("New calendar link made. The old link no longer works.")


class ICalLinkRevokeView(_ObjectAction):
    def post(self, request, *args, **kwargs):
        links.revoke_link(self.link)
        return self.done("Calendar link revoked.")


# --- links held by their own people: team contacts and referees -----------------------------


def _personal_link(request, tournament, scope, **target):
    """``{"url", "webcal", "link"}`` for the target's active link, or ``None``. The URL is shown
    to the people who may hold it, never in a mail."""
    link = links.active_link(tournament, scope, **target)
    if link is None:
        return None
    url = links.feed_url(link, request)
    return {"link": link, "url": url, "webcal": links.webcal_url(url)}


def is_host(user, tournament) -> bool:
    return Cap.TOURNAMENT_SETTINGS in staff_snapshot(user, tournament).caps()


def team_calendar(request, team):
    return _personal_link(request, team.league.tournament, "team", team=team)


def referee_calendar(request, referee):
    return _personal_link(request, referee.tournament, "referee", referee=referee)


class MyTeamCalendarView(LoginRequiredMixin, View):
    """POST ``action`` = create / rotate / revoke the calendar link of one of the caller's
    teams (a linked contact). Runs under the tournament lock: an archived tournament answers
    423. Someone who is not a contact is sent back with a message, never told whether the
    team exists."""

    http_method_names = ["post"]

    def post(self, request, team_pk):
        team = linked_teams(request.user).filter(pk=team_pk).first()
        if team is None:
            messages.error(request, "That team is not linked to your account.")
            return redirect("core:my_teams")
        action = request.POST.get("action")
        if action in ("rotate", "revoke") and not is_host(request.user, team.league.tournament):
            # D-V3-8: a team's feed is public-facing; only a host replaces or turns it off.
            messages.error(
                request,
                "Only the organizers can replace or turn off a team's calendar link, because "
                "other people may be subscribed to it. Ask them if it has leaked.",
            )
            return redirect("core:my_teams")
        with transaction.atomic():
            try:
                lock_tournament(team.league.tournament_id)
            except TournamentArchived as exc:
                return archived_response(request, exc.tournament)
            message = links.apply_action(
                request.POST.get("action"),
                team.league.tournament,
                "team",
                team=team,
                actor=request.user,
            )
        if message is None:
            messages.error(request, "Choose what to do with the calendar link.")
        else:
            messages.success(request, message)
        return redirect("core:my_teams")


class MyMatchesCalendarView(TournamentLockedPostMixin, LoginRequiredVisibleMixin, View):
    """The same for a referee's own link, on My matches. 404 unless the caller is a referee
    of this tournament (the page's own rule)."""

    http_method_names = ["post"]

    @cached_property
    def referee(self):
        return self.tournament.referees.filter(
            person__user=self.request.user, person__status=Person.Status.APPROVED
        ).first()

    def has_required_role(self, user, tournament) -> bool:
        # Before the archive lock: a non-referee gets the 404, only a referee the 423.
        if self.referee is None:
            raise Http404("You are not a referee in this tournament.")
        return True

    def post(self, request, *args, **kwargs):
        referee = self.referee
        message = links.apply_action(
            request.POST.get("action"),
            self.tournament,
            "referee",
            referee=referee,
            actor=request.user,
        )
        if message is None:
            messages.error(request, "Choose what to do with the calendar link.")
        else:
            messages.success(request, message)
        return redirect(self.url("tournament:my_matches"))
