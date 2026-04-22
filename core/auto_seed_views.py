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


def _parse_confirmed_tied_ids(post):
    """Read the ``confirmed_tied_ids`` hidden field(s) from a POST and
    return them as a ``frozenset[int]``, or ``None`` when the host did
    not confirm.

    Non-integer values are dropped silently: the confirm template is
    the only emitter and only writes team pks, so a caller who sends
    anything else is the adversary. Returning the parsed frozenset
    keeps their forged input from ever matching the computed tied set.
    """
    raw = post.getlist("confirmed_tied_ids")
    if not raw:
        return None
    parsed = set()
    for value in raw:
        # getlist() always returns ``str``, so only ValueError can
        # fire from int(). Non-int payload is adversarial; drop it.
        try:
            parsed.add(int(value))
        except ValueError:
            continue
    return frozenset(parsed)


class StageEntryPopulateFromSourceView(HostRequiredMixin, _StageScopedMixin, View):
    """Populate the target SE stage's StageEntry rows from the
    configured source stage's standings.

    POST-only. First POST may raise ``AutoSeedTieAtCut`` and
    render the confirm template; a second POST carrying
    ``confirmed_tied_ids`` (one per tied team) re-runs the
    service, which commits only if the confirmed set still
    matches the currently-computed tied set.
    """

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        stage = self.get_stage()
        confirm_tied_for = _parse_confirmed_tied_ids(request.POST)
        try:
            result = auto_seed_from_source(
                stage, confirm_tied_for=confirm_tied_for, actor=request.user
            )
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
        # Sorted to give the template a stable order AND let the
        # round-tripped hidden fields form a canonical string that
        # doesn't change between renders for the same tied set.
        tied_ids_for_form = sorted(tied_ids)
        return {
            "tournament": self.tournament,
            "league": self.get_league(),
            "stage": stage,
            "source_stage": source_stage,
            "cut_position": exc.cut_position,
            "tied_rows": rows,
            "tied_team_ids": tied_ids_for_form,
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
