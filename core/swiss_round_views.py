"""Host-facing Swiss next-round UI (#54).

One view, GET + POST on two URL routes that both resolve to the same
class (per spec §3.2). GET renders a confirm page; POST will (in a
later task) call ``generate_swiss_round`` and redirect to Progress.

See docs/superpowers/specs/2026-04-28-swiss-next-round-ui-design.md.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import NamedTuple

from django.shortcuts import render
from django.views import View

from core.mixins import HostRequiredMixin, _StageScopedMixin
from core.models import StageEntry, StageRound
from soccer import standings
from soccer.fixtures import prior_bye_team_ids, select_bye


class _Precondition(NamedTuple):
    label: str
    status: str  # "ok" | "warn" | "fail"
    detail: str


class _StandingsLine(NamedTuple):
    rank: int
    team_name: str
    points: int


@dataclass
class _NextRoundPlan:
    current_round_index: int
    target_round_index: int
    swiss_rounds_max: int | None
    active_entry_count: int
    predicted_match_count: int
    bye_recipient_name: str | None = None
    top_standings: list[_StandingsLine] = field(default_factory=list)
    preconditions: list[_Precondition] = field(default_factory=list)

    @property
    def can_generate(self) -> bool:
        return all(p.status != "fail" for p in self.preconditions)


def _build_next_round_plan(stage) -> _NextRoundPlan:
    """Pure read; never writes. Safe on every confirm-page render."""
    config = getattr(stage, "soccer_config", None)
    swiss_rounds_max = config.swiss_rounds if config is not None else None

    rows = standings.compute(stage)
    active_team_ids = set(
        stage.entries.filter(status=StageEntry.Status.ACTIVE).values_list("team_id", flat=True)
    )
    active_ranked = [row.team for row in rows if row.team.pk in active_team_ids]

    last = (
        StageRound.objects.filter(stage=stage)
        .order_by("-index")
        .values_list("index", flat=True)
        .first()
    )
    current_round_index = last or 0
    target_round_index = current_round_index + 1
    active_entry_count = len(active_ranked)
    predicted_match_count = (active_entry_count + 1) // 2 if active_entry_count >= 2 else 0

    bye_recipient_name: str | None = None
    if active_entry_count >= 2 and active_entry_count % 2 == 1:
        chosen = select_bye(active_ranked, prior_bye_team_ids=prior_bye_team_ids(stage))
        bye_recipient_name = chosen.name if chosen is not None else None

    top_standings = [
        _StandingsLine(rank=row.rank, team_name=row.team.name, points=row.points)
        for row in rows[:3]
    ]

    return _NextRoundPlan(
        current_round_index=current_round_index,
        target_round_index=target_round_index,
        swiss_rounds_max=swiss_rounds_max,
        active_entry_count=active_entry_count,
        predicted_match_count=predicted_match_count,
        bye_recipient_name=bye_recipient_name,
        top_standings=top_standings,
    )


class StageNextRoundView(HostRequiredMixin, _StageScopedMixin, View):
    """GET renders the confirm plan; POST runs generate_swiss_round.

    Host-only via ``HostRequiredMixin``. Editors get 403; viewers on
    public tournaments get 403; viewers/anon on private tournaments
    get 404. PUT/PATCH/DELETE/TRACE are stripped so a CSRF'd PUT
    cannot bypass later precondition checks.
    """

    template_name = "stage/swiss_next_round_confirm.html"
    http_method_names = ["get", "post", "head", "options"]

    def _context(self):
        stage = self.get_stage()
        return {
            "tournament": self.tournament,
            "league": self.get_league(),
            "stage": stage,
            "plan": _build_next_round_plan(stage),
        }

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self._context())
