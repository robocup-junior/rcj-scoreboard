"""The live scores as Django gives them: a page comes here for a new pass, and under a server without
``rcj_scoreboard.asgi`` (runserver) for the scores themselves."""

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
    """The same message a page gets first on its WebSocket, and a new pass for it. Here the page's
    access is checked again."""

    def get(self, request, *args, **kwargs):
        return JsonResponse(
            {
                "now": int(time.time() * 1000),
                "states": states_of(self.tournament),
                "all": True,
                "pass": live_socket.pass_for(self.tournament),
            }
        )
