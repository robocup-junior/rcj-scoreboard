"""Populate a single-elim stage's entries from its seed-source standings (POST only)."""

from django.contrib import messages
from django.core import signing
from django.shortcuts import redirect, render
from django.views import View

from core.mixins import CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin
from core.models import StageEntry
from core.roles import Cap
from soccer.services import (
    AutoSeedError,
    AutoSeedTieAtCut,
    ConfirmedCutSnapshot,
    auto_seed_from_source,
)

# The salt keeps tokens signed for other purposes (e.g. password reset) from replaying here.
_CONFIRM_SALT = "soccer.auto_seed.cut_snapshot"
# Long enough to review the tie, short enough that a stale tab can't confirm drifted state.
_CONFIRM_MAX_AGE_SECONDS = 3600


def _serialize_cut_snapshot(snapshot):
    """Signed token for a hidden field; sets are sorted so equal snapshots encode equally."""
    return signing.dumps(
        {
            "cut": snapshot.cut_position,
            "tied": sorted(snapshot.tied_ids),
            "qual": sorted(snapshot.qualifying_ids),
        },
        salt=_CONFIRM_SALT,
    )


def _is_int_list(value) -> bool:
    return isinstance(value, list) and all(isinstance(x, int) for x in value)


def _deserialize_cut_snapshot(token):
    """The ``ConfirmedCutSnapshot`` in ``token``, or ``None`` if missing/forged/expired/malformed."""
    if not token:
        return None
    try:
        payload = signing.loads(token, salt=_CONFIRM_SALT, max_age=_CONFIRM_MAX_AGE_SECONDS)
    except signing.BadSignature:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("cut"), int):
        return None
    tied, qual = payload.get("tied"), payload.get("qual")
    if not _is_int_list(tied) or not _is_int_list(qual):
        return None
    return ConfirmedCutSnapshot(
        cut_position=payload["cut"], tied_ids=frozenset(tied), qualifying_ids=frozenset(qual)
    )


class StageEntryPopulateFromSourceView(
    CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, View
):
    """A tie at the cut renders a confirm page; its signed token lets the re-POST commit
    only if the cut, tied and qualifying teams are unchanged."""

    required_caps = Cap.LEAGUE_CONFIGURE

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        stage = self.stage
        confirm_cut = _deserialize_cut_snapshot(request.POST.get("confirmed_cut_token"))
        try:
            result = auto_seed_from_source(stage, confirm_cut=confirm_cut, actor=request.user)
        except AutoSeedTieAtCut as exc:
            return render(
                request,
                "stage_entry/populate_from_source_confirm.html",
                self._confirm_context(exc),
            )
        except AutoSeedError as exc:
            messages.error(request, str(exc))
            return redirect(self.url("tournament:entry_list"))
        count = len(result.entries)
        messages.success(
            request,
            f"Populated {count} seeded entr{'y' if count == 1 else 'ies'} "
            f"from {stage.soccer_config.seed_source_stage.name}.",
        )
        return redirect(self.url("tournament:entry_list"))

    def _confirm_context(self, exc):
        source_stage = self.stage.soccer_config.seed_source_stage
        withdrawn_ids = set(
            source_stage.entries.filter(status=StageEntry.Status.WITHDRAWN).values_list(
                "team_id", flat=True
            )
        )
        tied_ids = frozenset(team.pk for team in exc.tied_teams)
        cut = exc.cut_position
        snapshot = ConfirmedCutSnapshot(
            cut_position=cut,
            tied_ids=tied_ids,
            qualifying_ids=frozenset(r.team.pk for r in exc.source_rows if r.rank <= cut),
        )
        return {
            **self.scope_context(),
            "source_stage": source_stage,
            "cut_position": cut,
            "tied_rows": [
                {
                    "team": r.team,
                    "points": r.points,
                    "goal_diff": r.goal_diff,
                    "h2h_points": r.h2h_points,
                    "h2h_goal_diff": r.h2h_goal_diff,
                    "rank": r.rank,
                    "qualifies_for_target": r.rank <= cut,
                    "is_withdrawn": r.team.pk in withdrawn_ids,
                }
                for r in exc.source_rows
                if r.team.pk in tied_ids
            ],
            "confirmed_cut_token": _serialize_cut_snapshot(snapshot),
        }
