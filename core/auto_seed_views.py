"""POST-only view for #25 auto-seed from source stage.

See ``docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md``.
"""

from django.shortcuts import redirect
from django.urls import reverse
from django.views import View

from core.mixins import HostRequiredMixin, _StageScopedMixin


class StageEntryPopulateFromSourceView(HostRequiredMixin, _StageScopedMixin, View):
    """Populate the target SE stage's StageEntry rows from the
    configured source stage's standings.

    POST-only. First POST may raise ``AutoSeedTieAtCut`` and
    render the confirm template; a second POST with ``confirmed=1``
    re-runs the service and commits.
    """

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        # Body filled in by Task 14.
        return redirect(self._list_url())

    def _list_url(self):
        return reverse(
            "tournament:entry_list",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
                "pk": self.get_stage().pk,
            },
        )
