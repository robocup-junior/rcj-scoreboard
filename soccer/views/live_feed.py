"""The host's live feed page for game controllers: feed tokens, team aliases, unmatched
updates, staged finals.

One route (``tournament:live_feed``); every POST names its ``action``. A minted token's secret
is in that one response only (``no-store``); the database keeps its hash.
"""

from __future__ import annotations

from datetime import timedelta

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.generic import TemplateView

from core.concurrency import posted_token_matches
from core.mixins import CapabilityRequiredMixin, TournamentLockedPostMixin
from core.models import Field, League, Team
from core.roles import Cap
from soccer.models import ControllerUpdate, LiveFeedToken, Match, TeamAlias
from soccer.services import live_feed as feed

MAX_HOURS = 24 * 14
DEFAULT_HOURS = 24 * 4
LIST_LIMIT = 50


def _int(value):
    try:
        return int(value)
    except TypeError, ValueError:
        return None


class LiveFeedView(TournamentLockedPostMixin, CapabilityRequiredMixin, TemplateView):
    template_name = "soccer/live_feed.html"
    required_caps = Cap.TOURNAMENT_SETTINGS

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        t = self.tournament
        teams = Team.objects.filter(league__in=self._leagues()).select_related("league")
        ctx.update(
            leagues=self._leagues(),
            fields=list(
                Field.objects.filter(tournament=t).order_by("name").values_list("pk", "name")
            ),
            teams=[
                (team.pk, f"{team.league.abbrev} · {team.name}")
                for team in teams.order_by("league__order", "name")
            ],
            tokens=list(
                LiveFeedToken.objects.filter(tournament=t).select_related(
                    "league", "field", "created_by"
                )
            ),
            aliases=list(
                TeamAlias.objects.filter(league__tournament=t).select_related("league", "team")
            ),
            unmatched=feed.unmatched_rows(t, LIST_LIMIT),
            staged=list(
                feed.staged_finals(tournament=t)
                .exclude(status=ControllerUpdate.Status.UNMATCHED)
                .select_related("match__home_team", "match__away_team", "token")[:LIST_LIMIT]
            ),
            recent=list(
                ControllerUpdate.objects.filter(tournament=t).select_related("match", "token")[:20]
            ),
            default_hours=DEFAULT_HOURS,
            max_hours=MAX_HOURS,
            api_url=self.request.build_absolute_uri(reverse("live_api:events")),
            max_number=TeamAlias.MAX_NUMBER,
            now=timezone.now(),
        )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        action = request.POST.get("action", "")
        handler = getattr(self, f"_do_{action}", None) if action.isidentifier() else None
        if handler is None:
            messages.error(request, "Choose what to do.")
            return redirect(self.url("tournament:live_feed"))
        return handler(request)

    def _back(self):
        return redirect(self.url("tournament:live_feed"))

    def _leagues(self):
        """The leagues controllers can report on."""
        return self.tournament.leagues.filter(league_type=League.Type.SOCCER)

    # Tokens

    def _do_mint(self, request):
        label = request.POST.get("label", "").strip()[:80]
        hours = _int(request.POST.get("hours"))
        league = self._leagues().filter(pk=_int(request.POST.get("league"))).first()
        field = Field.objects.filter(
            tournament=self.tournament, pk=_int(request.POST.get("field"))
        ).first()
        if not label or hours is None or not 1 <= hours <= MAX_HOURS:
            messages.error(
                request, f"Give the token a name and a lifetime of 1 to {MAX_HOURS} hours."
            )
            return self._back()
        # A league or field deleted meanwhile must not make a token without that limit.
        if (request.POST.get("league") and league is None) or (
            request.POST.get("field") and field is None
        ):
            messages.error(request, "That league or field is gone. Choose again.")
            return self._back()
        token, secret = LiveFeedToken.mint(
            tournament=self.tournament,
            created_by=request.user,
            label=label,
            ttl=timedelta(hours=hours),
            league=league,
            field=field,
        )
        response = self.render_to_response(
            self.get_context_data(new_token=token, new_secret=secret)
        )
        response["Cache-Control"] = "no-store"
        return response

    def _do_revoke(self, request):
        token = LiveFeedToken.objects.filter(
            tournament=self.tournament, pk=_int(request.POST.get("token")), revoked_at=None
        ).first()
        if token is None:
            messages.error(request, "That token is already revoked or gone.")
            return self._back()
        token.revoked_at = timezone.now()
        token.save(update_fields=["revoked_at"])
        messages.success(request, f"Revoked {token.label}. Its controller can no longer send.")
        return self._back()

    # Team aliases

    def _do_alias_add(self, request):
        team = (
            Team.objects.filter(league__in=self._leagues(), pk=_int(request.POST.get("team")))
            .select_related("league")
            .first()
        )
        number = _int(request.POST.get("external_number") or None)
        name = request.POST.get("external_name", "").strip()[:120]
        if team is None or (number is None and not name):
            messages.error(request, "Choose a team and give the controller's number or name.")
            return self._back()
        if number is not None and not 0 <= number <= TeamAlias.MAX_NUMBER:
            messages.error(request, f"The number must be from 0 to {TeamAlias.MAX_NUMBER}.")
            return self._back()
        try:
            with transaction.atomic():
                alias = TeamAlias.objects.create(
                    league=team.league, team=team, external_number=number, external_name=name
                )
        except IntegrityError:
            messages.error(request, "That number or name already points to a team in this league.")
            return self._back()
        messages.success(request, f"Updates naming {alias.said} now go to {team.name}.")
        return self._back()

    def _do_alias_delete(self, request):
        alias = TeamAlias.objects.filter(
            league__tournament=self.tournament, pk=_int(request.POST.get("alias"))
        ).first()
        if alias is not None:
            alias.delete()
            messages.success(request, "Alias removed.")
        return self._back()

    # Unmatched updates and staged finals

    def _event(self, request):
        return (
            ControllerUpdate.objects.select_for_update()
            .filter(tournament=self.tournament, pk=_int(request.POST.get("item")))
            .first()
        )

    def _stale(self, request, event, **typed):
        """A 409 when the row is about another match, or was dealt with, since the page showed it."""
        if posted_token_matches(event.decision_token, request.POST):
            return None
        host = event.handled_by
        if host is not None:
            error = f"Not saved: {host.get_full_name() or host.email} has dealt with this update."
        else:
            error = "Not saved: the controller has moved on or found its match since."
        return render(
            request,
            "crud/conflict.html",
            {"error": error, "latest_url": self.url("tournament:live_feed"), "settings": typed},
            status=409,
        )

    def _do_assign(self, request):
        event = self._event(request)
        code = request.POST.get("code", "").strip()
        if event is None or not code:
            messages.error(request, "Choose an update and give a match code.")
            return self._back()
        swapped = "swapped" in request.POST
        typed = {"Match code": code, "Home and away are swapped": "Yes" if swapped else "No"}
        if stale := self._stale(request, event, **typed):
            return stale
        if event.status != ControllerUpdate.Status.UNMATCHED:
            messages.error(request, "That update already has its match.")
            return self._back()
        target = Match.objects.filter(stage__league__tournament=self.tournament, code=code).first()
        if target is None:
            messages.error(request, f"No match with the code {code}.")
            return self._back()
        try:
            feed.assign_session(event, target, swapped=swapped, host=request.user)
        except feed.OutsideToken as exc:
            messages.error(request, f"Not assigned: {exc}.")
            return self._back()
        messages.success(request, f"Assigned to {code}, with the controller's later updates.")
        return self._back()

    def _do_confirm(self, request):
        event = self._event(request)
        if event is not None and (stale := self._stale(request, event)):
            return stale
        if event is None or not event.waits_for_confirmation:
            messages.error(request, "Only a waiting final for a match can be confirmed here.")
            return self._back()
        if feed.confirm_final(event, host=request.user):
            messages.success(request, f"Saved the result of {event.match.code}.")
            if event.final_note:
                messages.warning(request, f"{event.final_note} Please contact an organizer.")
        else:
            messages.error(request, f"Not saved: {event.final_note}")
        return self._back()

    def _do_dismiss(self, request):
        event = self._event(request)
        if event is None:
            messages.error(request, "That update is gone.")
            return self._back()
        if stale := self._stale(request, event):
            return stale
        if event.final_state not in (ControllerUpdate.Final.NONE, ControllerUpdate.Final.STAGED):
            messages.error(request, "That update was already dealt with.")
            return self._back()
        feed.dismiss(event, host=request.user)
        messages.success(request, "Dismissed.")
        return self._back()
