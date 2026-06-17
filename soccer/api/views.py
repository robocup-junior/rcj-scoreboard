"""JSON views for the referee result API (token-authenticated)."""

from django.http import JsonResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django_ratelimit.decorators import ratelimit

from soccer.scheduling import effective_match_duration

from .auth import authenticate_capability_token


def _match_payload(match):
    tournament = match.stage.league.tournament
    return {
        "match_code": match.code,
        "home_team": match.home_team.name if match.home_team_id else None,
        "away_team": match.away_team.name if match.away_team_id else None,
        "venue": match.venue.short_name if match.venue_id else None,
        "scheduled_start": match.scheduled_start.isoformat() if match.scheduled_start else None,
        "duration_seconds": int(effective_match_duration(match).total_seconds()),
        "timezone": tournament.timezone,
        "version": match.version,
        "status": match.status,
    }


@method_decorator(csrf_exempt, name="dispatch")
class MatchDetailAPIView(View):
    @method_decorator(ratelimit(key="ip", rate="120/h", method="GET", block=False))
    def get(self, request):
        if getattr(request, "limited", False):
            return JsonResponse({"ok": False, "reason": "rate_limited"}, status=429)
        token = authenticate_capability_token(request)
        if token is None:
            return JsonResponse({"ok": False, "reason": "unauthorized"}, status=401)
        return JsonResponse({"ok": True, **_match_payload(token.match)}, status=200)


@method_decorator(csrf_exempt, name="dispatch")
class MatchResultAPIView(View):
    def post(self, request):
        return JsonResponse({"ok": False, "reason": "not_implemented"}, status=501)
