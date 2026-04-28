"""Host-facing Swiss next-round UI (#54).

One view, GET + POST on two URL routes that both resolve to the same
class (per spec §3.2). GET renders a confirm page; POST will (in a
later task) call ``generate_swiss_round`` and redirect to Progress.

See docs/superpowers/specs/2026-04-28-swiss-next-round-ui-design.md.
"""

from __future__ import annotations

from django.shortcuts import render
from django.views import View

from core.mixins import HostRequiredMixin, _StageScopedMixin


class StageNextRoundView(HostRequiredMixin, _StageScopedMixin, View):
    """GET renders the confirm plan; POST runs generate_swiss_round.

    Host-only via ``HostRequiredMixin``. Editors get 403; viewers on
    public tournaments get 403; viewers/anon on private tournaments
    get 404. PUT/PATCH/DELETE/TRACE are stripped so a CSRF'd PUT
    cannot bypass later precondition checks.
    """

    template_name = "stage/swiss_next_round_confirm.html"
    http_method_names = ["get", "post", "head", "options"]

    def get(self, request, *args, **kwargs):
        ctx = {
            "tournament": self.tournament,
            "league": self.get_league(),
            "stage": self.get_stage(),
        }
        return render(request, self.template_name, ctx)
