"""The Controllers tab of the Live section, for hosts: feed tokens, what the controllers call the
teams, staged finals.

One route (``tournament:live_feed``); every POST names its ``action``. A minted token's secret
is in that one response only (``no-store``); the database keeps its hash.
"""

from __future__ import annotations

from datetime import timedelta

from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.generic import TemplateView

from core.concurrency import posted_token_matches
from core.mixins import CapabilityRequiredMixin, TournamentLockedPostMixin
from core.models import Field, League
from core.roles import Cap
from soccer.models import ControllerTeam, ControllerUpdate, LiveFeedToken, Match
from soccer.publish.snapshot import turned
from soccer.services import live_feed as feed
from soccer.services import live_push, live_teams
from soccer.views.live_section import live_tabs

MAX_HOURS = 24 * 14
DEFAULT_HOURS = 24 * 4
LIST_LIMIT = 50


def _int(value):
    try:
        return int(value)
    except TypeError, ValueError:
        return None


def _is_turned(state) -> bool:
    return turned(state.teams, (state.match.home_team_id, state.match.away_team_id))


class LiveFeedView(TournamentLockedPostMixin, CapabilityRequiredMixin, TemplateView):
    template_name = "soccer/live_feed.html"
    required_caps = Cap.TOURNAMENT_SETTINGS

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        t = self.tournament
        staged = list(
            feed.staged_finals(tournament=t).select_related(
                "match__home_team", "match__away_team", "home_team", "away_team", "token"
            )[:LIST_LIMIT]
        )
        ctx.update(
            tabs=live_tabs(self, "controllers"),
            leagues=self._leagues(),
            fields=list(
                Field.objects.filter(tournament=t).order_by("name").values_list("pk", "name")
            ),
            tokens=list(
                LiveFeedToken.objects.filter(tournament=t).select_related(
                    "league", "field", "created_by"
                )
            ),
            live=[self._live(state) for state in self._live_states()[:LIST_LIMIT]],
            controller_teams=list(
                ControllerTeam.objects.filter(league__tournament=t).select_related("league", "team")
            ),
            staged=[self._staged(item) for item in staged],
            recent=list(
                ControllerUpdate.objects.filter(tournament=t).select_related("match", "token")[:20]
            ),
            default_hours=DEFAULT_HOURS,
            max_hours=MAX_HOURS,
            api_url=self.request.build_absolute_uri(reverse("live_api:events")),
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

    # Who plays

    def _live_states(self):
        return (
            live_push.followed()
            .filter(match__stage__league__tournament=self.tournament)
            .filter(match__status=Match.Status.SCHEDULED)
            .select_related("match__home_team", "match__away_team", "match__field")
            .order_by("match__scheduled_start", "match__number")
        )

    @staticmethod
    def _live(state) -> dict:
        """A match that is being reported, with the teams that the live score shows, in the
        order of the match."""
        sides = [(state.home_team, state.home), (state.away_team, state.away)]
        if _is_turned(state):
            sides.reverse()
        (home, home_goals), (away, away_goals) = sides
        return {
            "state": state,
            "home": home,
            "away": away,
            "score": f"{home_goals}\N{EN DASH}{away_goals}",
            "differs": set(live_teams.planned(state)) != set(state.teams),
            "teams": list(
                state.match.stage.league.teams.order_by("name").values_list("pk", "name")
            ),
            "token": live_teams.token(state),
            "home_id": f"live-home-{state.pk}",
            "away_id": f"live-away-{state.pk}",
        }

    def _do_show_teams(self, request):
        """The teams that the live score of a match shows: any two of its league, or the planned
        ones again."""
        # Locked before the token is checked: a controller may change the teams at any moment.
        states = self._live_states().select_for_update(of=("self",))
        state = states.filter(pk=_int(request.POST.get("item"))).first()
        if state is None:
            messages.error(request, "Nobody reports that match any more.")
            return self._back()
        if not posted_token_matches(live_teams.token(state), request.POST):
            error = "Not changed: other teams were set for this live score since."
            return self._conflict(request, error)
        if "planned" in request.POST:
            teams = live_teams.planned(state)
        else:
            teams = tuple(_int(request.POST.get(side)) for side in ("home", "away"))
            known = state.match.stage.league.teams.filter(pk__in=[pk for pk in teams if pk])
            if known.count() != 2:
                messages.error(request, "Pick two different teams of the league.")
                return self._back()
            teams = teams[::-1] if _is_turned(state) else teams
        live_teams.show(state, teams, host=request.user)
        messages.success(request, f"The live score of {state.match.code} shows these teams now.")
        return self._back()

    def _conflict(self, request, error):
        latest = {"error": error, "latest_url": self.url("tournament:live_feed"), "settings": {}}
        return render(request, "crud/conflict.html", latest, status=409)

    # What the controllers call the teams

    def _do_forget_team(self, request):
        row = ControllerTeam.objects.filter(
            league__tournament=self.tournament, pk=_int(request.POST.get("item"))
        ).first()
        if row is not None:
            row.delete()
            messages.success(request, f"Removed. {row.controller} asks its operator again.")
        return self._back()

    # Staged finals

    @staticmethod
    def _staged(event) -> dict:
        """A waiting final: how its score can be saved, and who played, if not the match's teams."""
        match, played = event.match, None
        if match and set(event.teams) != {match.home_team_id, match.away_team_id}:
            names = [team.name if team else "?" for team in (event.home_team, event.away_team)]
            played = " vs ".join(reversed(names) if event.swapped else names)
        return {"item": event, "played": played, "choices": feed.final_choices(event)}

    def _event(self, request):
        return (
            ControllerUpdate.objects.select_for_update()
            .filter(tournament=self.tournament, is_final=True, pk=_int(request.POST.get("item")))
            .first()
        )

    def _stale(self, request, event):
        """A 409 when the final was dealt with, or its match turned round, since the page showed it."""
        if posted_token_matches(event.decision_token, request.POST):
            return None
        host = event.handled_by
        if host is not None:
            error = f"Not saved: {host.get_full_name() or host.email} has dealt with this update."
        else:
            error = "Not saved: the match has changed since."
        return self._conflict(request, error)

    def _do_confirm(self, request):
        event = self._event(request)
        if event is not None and (stale := self._stale(request, event)):
            return stale
        if event is None or not event.waits_for_confirmation:
            messages.error(request, "Only a waiting final for a match can be confirmed here.")
            return self._back()
        turned = {"0": False, "1": True}.get(request.POST.get("turned"))
        if feed.confirm_final(event, host=request.user, turned=turned):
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
        if event.final_state != ControllerUpdate.Final.STAGED:
            messages.error(request, "That update was already dealt with.")
            return self._back()
        feed.dismiss(event, host=request.user)
        messages.success(request, "Dismissed.")
        return self._back()
