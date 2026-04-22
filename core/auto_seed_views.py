"""POST-only view for #25 auto-seed from source stage.

See ``docs/superpowers/specs/2026-04-22-auto-seed-from-source-design.md``.
"""

from django.contrib import messages
from django.core import signing
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views import View

from core.mixins import HostRequiredMixin, _StageScopedMixin
from core.tournament_views import _nav_items
from soccer.services import (
    AutoSeedError,
    AutoSeedTieAtCut,
    ConfirmedCutSnapshot,
    auto_seed_from_source,
)

# Namespacing salt for the confirm-snapshot signed token.
# Django signs every token with SECRET_KEY + this salt, so a token
# issued for a different domain (e.g. password reset) cannot be
# replayed here, and vice versa.
_CONFIRM_SALT = "soccer.auto_seed.cut_snapshot"
# Tokens older than this are refused. An hour is plenty for a host
# to review the modal and click Confirm without also surviving a
# stale-tab scenario where source state drifted under them.
_CONFIRM_MAX_AGE_SECONDS = 3600


def _serialize_cut_snapshot(snapshot):
    """Encode a ConfirmedCutSnapshot into a signed token suitable
    for a hidden form field. Set members are serialised as sorted
    lists so the same snapshot value always produces the same
    string — important for determinism when debugging or testing."""
    return signing.dumps(
        {
            "cut": snapshot.cut_position,
            "tied": sorted(snapshot.tied_ids),
            "qual": sorted(snapshot.qualifying_ids),
        },
        salt=_CONFIRM_SALT,
    )


def _deserialize_cut_snapshot(token):
    """Decode + signature-verify a confirm token. Returns a
    ``ConfirmedCutSnapshot`` or ``None`` on any failure (bad
    signature, expired, malformed payload, missing token)."""
    if not token:
        return None
    try:
        payload = signing.loads(token, salt=_CONFIRM_SALT, max_age=_CONFIRM_MAX_AGE_SECONDS)
    except signing.BadSignature:
        return None
    if not isinstance(payload, dict):
        return None
    cut = payload.get("cut")
    tied = payload.get("tied")
    qual = payload.get("qual")
    if not isinstance(cut, int) or not isinstance(tied, list) or not isinstance(qual, list):
        return None
    if not all(isinstance(x, int) for x in tied) or not all(isinstance(x, int) for x in qual):
        return None
    return ConfirmedCutSnapshot(
        cut_position=cut,
        tied_ids=frozenset(tied),
        qualifying_ids=frozenset(qual),
    )


class StageEntryPopulateFromSourceView(HostRequiredMixin, _StageScopedMixin, View):
    """Populate the target SE stage's StageEntry rows from the
    configured source stage's standings.

    POST-only. First POST may raise ``AutoSeedTieAtCut`` and
    render the confirm template; a second POST carrying the
    signed ``confirmed_cut_token`` hidden field re-runs the
    service, which commits only if the snapshot encoded in the
    token (cut_position, tied team IDs, qualifying team IDs)
    still matches the currently-computed values.
    """

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        stage = self.get_stage()
        confirm_cut = _deserialize_cut_snapshot(request.POST.get("confirmed_cut_token"))
        try:
            result = auto_seed_from_source(stage, confirm_cut=confirm_cut, actor=request.user)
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
        tied_ids = frozenset(t.pk for t in exc.tied_teams)
        qualifying_ids = frozenset(r.team.pk for r in exc.source_rows if r.rank <= exc.cut_position)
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
        snapshot = ConfirmedCutSnapshot(
            cut_position=exc.cut_position,
            tied_ids=tied_ids,
            qualifying_ids=qualifying_ids,
        )
        return {
            "tournament": self.tournament,
            "league": self.get_league(),
            "stage": stage,
            "source_stage": source_stage,
            "cut_position": exc.cut_position,
            "tied_rows": rows,
            "confirmed_cut_token": _serialize_cut_snapshot(snapshot),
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
