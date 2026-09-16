"""Host-facing Swiss next-round UI (#54).

One view (``StageNextRoundView``) handles GET and POST on two URL
routes that both resolve to the same class (per spec §3.2):

* GET ``/rounds/next/confirm/`` (``tournament:stage_next_round_confirm``)
  renders a confirm page with a precondition list, summary card,
  bye-recipient preview, and top-3 standings preview.
* POST ``/rounds/next/`` (``tournament:stage_next_round``) re-checks
  the planner's preconditions server-side, calls
  ``generate_swiss_round`` (which runs inside its own
  ``transaction.atomic`` + ``SELECT FOR UPDATE`` on the Stage row),
  surfaces ``ValidationError`` / ``IntegrityError`` /
  failing-precondition cases as inline re-renders, and redirects to
  Progress on success with a flash that links to the auto-place
  confirm page.

See docs/superpowers/specs/2026-04-28-swiss-next-round-ui-design.md.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import NamedTuple

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.shortcuts import redirect, render
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.utils.html import escape
from django.utils.safestring import mark_safe
from django.views import View

from core.mixins import HostRequiredMixin, _StageScopedMixin
from core.models import StageEntry, StageRound
from soccer import standings
from soccer.fixtures import (
    GENERATED_MATCH_COUNT_ATTR,
    FixtureGenerationError,
    first_message_of,
    generate_swiss_round,
    previous_round_status,
    prior_bye_team_ids,
    select_bye,
)
from soccer.models import STAGE_TYPE_SWISS

logger = logging.getLogger(__name__)

__all__ = [
    "StageNextRoundView",
    "build_next_round_plan",
]


class _Precondition(NamedTuple):
    label: str
    #: Always one of {"ok", "fail"} today. ``can_generate`` blocks on
    #: "fail" only; a future non-blocking "warn" status would need a
    #: matching CSS rule (``.precond-list .precond-warn::before``)
    #: and a test pinning that warn does not disable the submit
    #: button. Today no code path emits any other value -- adding one
    #: should land alongside the test that pins the new contract.
    status: str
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

    @property
    def top_standings_has_results(self) -> bool:
        """True iff at least one team in the preview has earned any
        points -- i.e., at least one match has been scored. Suppresses
        the standings panel on a stage with no results yet, where every
        team would otherwise render as ``0 pts`` (visual noise that
        masquerades as informational signal).
        """
        return any(row.points > 0 for row in self.top_standings)


def build_next_round_plan(stage) -> _NextRoundPlan:
    """Pure read; never writes. Safe on every confirm-page render.

    This is the canonical "can the next round be generated right now?"
    predicate. ``plan.can_generate`` is True iff all preconditions pass.
    Progress and any other read-only caller should import this symbol
    rather than re-implementing the precondition logic.
    """
    config = getattr(stage, "soccer_config", None)
    swiss_rounds_max = config.swiss_rounds if config is not None else None

    rows = standings.compute(stage)
    active_team_ids = set(
        stage.entries.filter(status=StageEntry.Status.ACTIVE).values_list("team_id", flat=True)
    )
    # One pass: keep the full Row objects for the standings preview;
    # the bye-selection path only needs the .team attribute. Filter to
    # active-only -- withdrawn teams won't be paired in the upcoming
    # round, so showing them in the "going into the next round"
    # preview would mislead the host. The displayed `rank` is the
    # absolute rank from full standings (including withdrawn), so
    # filtering out a withdrawn team that ranks 2 leaves a gap
    # (#1 then #3) which is the correct intent: a withdrawn team still
    # earned its position; it just won't appear here.
    active_rows = [row for row in rows if row.team.pk in active_team_ids]
    active_ranked = [row.team for row in active_rows]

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
        for row in active_rows[:3]
    ]

    preconditions: list[_Precondition] = []

    # 1. Stage is Swiss
    if stage.stage_type == STAGE_TYPE_SWISS:
        preconditions.append(_Precondition("Stage is Swiss", "ok", ""))
    else:
        preconditions.append(
            _Precondition(
                "Stage is Swiss",
                "fail",
                "This action only applies to Swiss stages.",
            )
        )

    # 2. Number of Swiss rounds
    if swiss_rounds_max is None:
        preconditions.append(
            _Precondition(
                "Number of Swiss rounds",
                "fail",
                "Set how many Swiss rounds the stage should run — edit the "
                "stage to choose a number.",
            )
        )
    else:
        preconditions.append(
            _Precondition(
                "Number of Swiss rounds",
                "ok",
                f"{swiss_rounds_max} rounds planned.",
            )
        )

    # 3. At least 2 active entries
    if active_entry_count >= 2:
        preconditions.append(
            _Precondition(
                "At least 2 active entries",
                "ok",
                f"{active_entry_count} active",
            )
        )
    else:
        preconditions.append(
            _Precondition(
                "At least 2 active entries",
                "fail",
                "Swiss needs 2+ active teams.",
            )
        )

    # 4. Round 1 has been generated
    if current_round_index >= 1:
        preconditions.append(
            _Precondition(
                "Round 1 has been generated",
                "ok",
                "",
            )
        )
    else:
        preconditions.append(
            _Precondition(
                "Round 1 has been generated",
                "fail",
                "Generate round 1 from Entries first.",
            )
        )

    # 5. Previous round complete (only meaningful when target is round 2+)
    prev_status = previous_round_status(stage, target_round_index)
    if prev_status.state == "none":
        # No previous round (round 1 not yet generated, OR target is 1
        # because the stage has no rounds at all). The "Round 1 has been
        # generated" precondition above already covered this; skip
        # emitting a redundant row.
        pass
    elif prev_status.state == "empty":
        preconditions.append(
            _Precondition(
                "Previous round complete",
                "fail",
                f"Round {prev_status.previous_index} has no matches; the round "
                f"row appears to be hand-created. Ask an operator to inspect "
                f"or delete it.",
            )
        )
    elif prev_status.state == "incomplete":
        preconditions.append(
            _Precondition(
                "Previous round complete",
                "fail",
                f"Round {prev_status.previous_index} has {prev_status.outstanding} "
                f"scheduled match{pluralize(prev_status.outstanding, 'es')} outstanding.",
            )
        )
    else:  # "ok"
        preconditions.append(
            _Precondition(
                "Previous round complete",
                "ok",
                "",
            )
        )

    # 6. Within max rounds
    # When swiss_rounds_max is None, precondition #2 ("Number of Swiss
    # rounds") already failed -- no need to emit a redundant row here.
    if swiss_rounds_max is not None:
        if target_round_index <= swiss_rounds_max:
            preconditions.append(
                _Precondition(
                    "Within max rounds",
                    "ok",
                    f"Generating round {target_round_index} of {swiss_rounds_max}.",
                )
            )
        else:
            preconditions.append(
                _Precondition(
                    "Within max rounds",
                    "fail",
                    f"Round {target_round_index} exceeds configured max of {swiss_rounds_max}.",
                )
            )

    # 7. Bye candidate available (odd N only)
    if active_entry_count >= 2 and active_entry_count % 2 == 1:
        if bye_recipient_name is not None:
            # Detail intentionally does NOT name the bye recipient: the
            # alert above the standings panel already calls out
            # ``{bye_recipient_name}`` prominently, and naming them
            # here too just duplicates the heads-up. Keep the
            # precondition row's role to "yes/no there is a viable
            # candidate".
            preconditions.append(
                _Precondition(
                    "Bye candidate available",
                    "ok",
                    "An eligible bye recipient is available.",
                )
            )
        else:
            preconditions.append(
                _Precondition(
                    "Bye candidate available",
                    "fail",
                    "Every active team has already received a bye; finish the "
                    "stage early or drop a team.",
                )
            )

    return _NextRoundPlan(
        current_round_index=current_round_index,
        target_round_index=target_round_index,
        swiss_rounds_max=swiss_rounds_max,
        active_entry_count=active_entry_count,
        predicted_match_count=predicted_match_count,
        bye_recipient_name=bye_recipient_name,
        top_standings=top_standings,
        preconditions=preconditions,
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

    def _context(self, plan=None):
        """Build the template context. ``plan`` is optional: callers
        that have already built the plan (e.g. POST short-circuit)
        pass it in to avoid the extra DB round-trips that a second
        ``build_next_round_plan`` call would incur.
        """
        stage = self.get_stage()
        return {
            "tournament": self.tournament,
            "league": self.get_league(),
            "stage": stage,
            "plan": plan if plan is not None else build_next_round_plan(stage),
        }

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self._context())

    def post(self, request, *args, **kwargs):
        stage = self.get_stage()
        plan = build_next_round_plan(stage)
        if not plan.can_generate:
            # Re-check preconditions server-side before invoking the
            # generator. The disabled submit button is advisory UI; a
            # direct POST (curl, stale tab, race against an unfreeze)
            # must still be rejected. The page re-renders with the
            # precondition rows already showing the fail detail in
            # red, so a duplicate alert-danger banner repeating the
            # same text would just be noise -- emit a short
            # "submission blocked" message instead and let the
            # already-highlighted precondition row carry the
            # specifics.
            ctx = self._context(plan=plan)
            ctx["error_message"] = "Submission blocked: see the failing precondition above."
            return render(request, self.template_name, ctx)
        try:
            round_ = generate_swiss_round(stage, actor=request.user)
        except ValidationError as exc:
            # FixtureGenerationError IS-A ValidationError, so this
            # catches both the domain guard rejections from
            # generate_swiss_round itself AND any field-level
            # ValidationError raised by Match.save()._validate() when a
            # generator-built row violates a model invariant. The
            # former is an expected domain-rejection path; the latter
            # is an unexpected generator bug that operators should
            # see at ERROR level (the host still gets the same inline
            # re-render). The atomic transaction has rolled back any
            # partial writes in either case.
            if not isinstance(exc, FixtureGenerationError):
                logger.error(
                    "Unexpected ValidationError generating Swiss round for stage %s (pk=%s): %r",
                    stage.name,
                    stage.pk,
                    exc,
                    exc_info=True,
                )
            # Rebuild the plan after the rollback so the precondition
            # rows reflect post-attempt state -- a racing change (e.g.
            # an unfreeze) could have invalidated some preconditions
            # between our pre-flight check and the generator's lock,
            # and showing the stale snapshot would mislead the host
            # about the current state.
            ctx = self._context()
            ctx["error_message"] = first_message_of(exc)
            return render(request, self.template_name, ctx)
        except IntegrityError as exc:
            # DB-level constraint failure (CHECK / UNIQUE / FK) means
            # the input rows were rejected by Postgres rather than by
            # any Python validator -- usually a sign of corrupted
            # state (admin shell mutation, migration artifact). Log
            # at ERROR so production monitoring picks it up; show the
            # host a generic actionable message rather than a stack
            # trace. The transaction has rolled back, so no partial
            # state survives.
            logger.error(
                "IntegrityError generating Swiss round for stage %s (pk=%s): %r",
                stage.name,
                stage.pk,
                exc,
                exc_info=True,
            )
            # Rebuild the plan after the rollback (see ValidationError
            # handler comment).
            ctx = self._context()
            ctx["error_message"] = (
                "A database integrity error occurred while generating "
                "the round. The stage state appears corrupted; please "
                "contact an operator before retrying."
            )
            return render(request, self.template_name, ctx)
        league = self.get_league()
        # Use ``is None`` rather than ``or`` so a legitimate zero-match
        # round (theoretically reachable if the generator's invariants
        # ever change to allow it) does not fall through to a
        # post-commit DB read that races with a concurrent unfreeze.
        # Today the generator guarantees count >= 1 (n >= 2 active),
        # but the explicit None-check survives that invariant changing.
        # The attribute name lives in soccer.fixtures (single source of
        # truth shared with the producer in swiss.py).
        stashed_count = getattr(round_, GENERATED_MATCH_COUNT_ATTR, None)
        match_count = stashed_count if stashed_count is not None else round_.matches.count()
        autoplace_url = reverse(
            "tournament:stage_autoplace_confirm",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": league.abbrev,
                "pk": stage.pk,
            },
        )
        messages.success(
            request,
            mark_safe(
                f"Generated round {round_.index} with {match_count} "
                f"match{pluralize(match_count, 'es')}. "
                f'<a href="{escape(autoplace_url)}">Auto-place the new matches.</a>'
            ),
        )
        return redirect(
            "soccer:stage_progress",
            slug=self.tournament.slug,
            abbrev=league.abbrev,
            pk=stage.pk,
        )
