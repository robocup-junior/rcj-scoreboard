"""The live scores as JSON, for a page whose WebSocket (``soccer.services.live_socket``) does not connect."""

import time

from django.http import JsonResponse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache

from soccer.services import live_socket
from soccer.services.live_push import states_of
from soccer.views.overlay import OverlayKeyMixin


@method_decorator(never_cache, name="dispatch")
class LiveScoresView(OverlayKeyMixin, View):
    """The same message a page gets first on its WebSocket, and a new pass for it."""

    def get(self, request, *args, **kwargs):
        return JsonResponse(
            {
                "now": int(time.time() * 1000),
                "states": states_of(self.tournament),
                "all": True,
                "pass": live_socket.pass_for(self.tournament),
            }
        )
