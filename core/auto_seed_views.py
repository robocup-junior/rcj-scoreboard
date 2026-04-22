"""POST-only view for #25 auto-seed from source stage.

See ``docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md``.
"""

from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views import View

from core.mixins import HostRequiredMixin, _StageScopedMixin
from core.tournament_views import _nav_items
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
        except AutoSeedTieAtCut as exc:
            return render(
                request,
                "stage_entry/populate_from_source_confirm.html",
                self._confirm_context(stage, exc),
            )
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

    def _confirm_context(self, stage, exc):
        from core.models import StageEntry as _SE

        source_stage = stage.soccer_config.seed_source_stage
        withdrawn_team_ids = set(
            source_stage.entries.filter(status=_SE.Status.WITHDRAWN).values_list(
                "team_id", flat=True
            )
        )
        tied_ids = {t.pk for t in exc.tied_teams}
        rows = [
            {
                "team": r.team,
                "points": r.points,
                "goal_diff": r.goal_diff,
                "h2h_points": r.h2h_points,
                "h2h_goal_diff": r.h2h_goal_diff,
                "rank": r.rank,
                "qualifies_for_target": r.rank <= exc.cut_position,
                "is_withdrawn": r.team.pk in withdrawn_team_ids,
            }
            for r in exc.source_rows
            if r.team.pk in tied_ids
        ]
        return {
            "tournament": self.tournament,
            "league": self.get_league(),
            "stage": stage,
            "source_stage": source_stage,
            "cut_position": exc.cut_position,
            "tied_rows": rows,
            "nav_items": _nav_items(self.tournament),
        }

    def _list_url(self):
        return reverse(
            "tournament:entry_list",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
                "pk": self.get_stage().pk,
            },
        )
