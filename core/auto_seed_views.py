"""POST-only view for #25 auto-seed from source stage.

See ``docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md``.
"""

from django.contrib import messages
from django.shortcuts import redirect
from django.urls import reverse
from django.views import View

from core.mixins import HostRequiredMixin, _StageScopedMixin
from soccer.services import (
    AutoSeedError,
    AutoSeedTieAtCut,
    auto_seed_from_source,
)


class StageEntryPopulateFromSourceView(HostRequiredMixin, _StageScopedMixin, View):
    """Populate the target SE stage's StageEntry rows from the
    configured source stage's standings.

    POST-only. First POST may raise ``AutoSeedTieAtCut`` and
    render the confirm template; a second POST with ``confirmed=1``
    re-runs the service and commits.
    """

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        stage = self.get_stage()
        confirmed = request.POST.get("confirmed") == "1"
        try:
            result = auto_seed_from_source(stage, confirm_tied=confirmed, actor=request.user)
        except AutoSeedTieAtCut:
            # Task 16 will render the confirm template; for now fall
            # through to a redirect so happy-path tests pass.
            raise
        except AutoSeedError as exc:
            messages.error(request, str(exc))
            return redirect(self._list_url())
        source_stage = stage.soccer_config.seed_source_stage
        messages.success(
            request,
            f"Populated {len(result.entries)} seeded "
            f"entr{'y' if len(result.entries) == 1 else 'ies'} "
            f"from {source_stage.name}.",
        )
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
