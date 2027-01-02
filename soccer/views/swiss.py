"""Swiss next-round action (``schedule.edit``): confirm page, then ``generate_swiss_round`` on POST."""

import logging
from dataclasses import dataclass, field
from typing import NamedTuple

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.shortcuts import redirect
from django.template.defaultfilters import pluralize

from core.models import StageRound
from core.web.actions import (
    ActionPlan,
    Checklist,
    StageActionView,
    edit_stage_fix,
    fix_link,
    manage_teams_fix,
    match_count,
)
from soccer.fixtures import (
    DELETED_ROW_COUNT_ATTR,
    NEEDS_SLOT_COUNT_ATTR,
    UNASSIGNED_REFEREE_COUNT_ATTR,
    FillNeedsConfirmation,
    FixtureGenerationError,
    first_message_of,
    generate_swiss_round,
    previous_round_status,
    prior_bye_team_ids,
    select_bye,
)
from soccer.fixtures.edits import HAND_SET_KEEP, FixtureEdits
from soccer.fixtures.proposal import require_fingerprint
from soccer.fixtures.swiss import _rank_roster, hand_set_rows
from soccer.models import STAGE_TYPE_SWISS, max_rounds_for
from soccer.results import standings
from soccer.views.fixture_preview import (
    PreviewData,
    build_preview,
    confirmed_kinds,
    fill_confirm_context,
    parse_edits,
    roster_for_checks,
)
from soccer.views.fixtures import generated_match_count

logger = logging.getLogger(__name__)

__all__ = ["StageNextRoundView", "build_next_round_plan"]


class _StandingsLine(NamedTuple):
    rank: int
    team_name: str
    points: int


@dataclass(kw_only=True)
class NextRoundPlan(ActionPlan):
    stage_name: str
    current_round_index: int
    target_round_index: int
    swiss_rounds_max: int | None
    active_entry_count: int
    predicted_match_count: int
    bye_recipient_name: str | None = None
    top_standings: list[_StandingsLine] = field(default_factory=list)
    preview: PreviewData | None = None
    # The round's matches that hold teams set by hand, and the answer to what Generate does
    # with them ("keep" / "redraw"; "" while the page still asks).
    hand_set: list = field(default_factory=list)
    hand_set_answer: str = ""

    @property
    def fingerprint(self) -> str:
        return self.preview.fingerprint if self.preview else ""

    @property
    def asks_hand_set(self) -> bool:
        """Pairs set by hand and no answer yet: the page asks before it shows any pairing."""
        return bool(self.hand_set) and not self.hand_set_answer and self.preconditions.passes

    @property
    def keeps_hand_set(self) -> bool:
        return self.hand_set_answer == HAND_SET_KEEP

    @property
    def can_run(self) -> bool:
        return super().can_run and not self.asks_hand_set

    @property
    def blocked_reason(self) -> str:
        if self.asks_hand_set:
            return "Choose above what to do with the pairs set by hand."
        return super().blocked_reason

    @property
    def top_standings_has_results(self) -> bool:
        """Hide the preview before any result: every team would read ``0 pts``."""
        return any(row.points > 0 for row in self.top_standings)

    @property
    def summary(self):
        return [
            ("Stage", f"{self.stage_name} · Swiss"),
            (
                "Current round",
                f"{self.current_round_index or '—'} of {self.swiss_rounds_max or '?'}",
            ),
            ("Target round", self.target_round_index),
            ("Active teams", self.active_entry_count),
            (
                "Matches to create",
                self.preview.proposal.match_count if self.preview else self.predicted_match_count,
            ),
        ]


_CONFIRM_URL_NAME = "tournament:stage_next_round_confirm"


def _previous_round_check(stage, target_round_index, checks):
    prev = previous_round_status(stage, target_round_index)
    if prev.state == "none":
        return  # "Round 1 has been generated" already covers it.
    label = "Previous round complete"
    if prev.state == "empty":
        checks.fail(
            label,
            f"Round {prev.previous_index} has no matches; the round row appears to be "
            f"hand-created. Ask the site administrators to fix this round.",
        )
    elif prev.state == "incomplete":
        checks.fail(
            label,
            # "Scheduled" is the status of a match without a result, with or without a time.
            f"Round {prev.previous_index} has {prev.outstanding} "
            f"match{pluralize(prev.outstanding, 'es')} without a result.",
            **fix_link(stage, "soccer:stage_progress", "Open stage progress"),
        )
    elif prev.withdrawn_open:
        n = prev.withdrawn_open
        checks.ok(
            label,
            f"{n} match{pluralize(n, 'es')} of withdrawn teams in round {prev.previous_index} "
            f"{pluralize(n, 'is,are')} still open; {pluralize(n, 'it stays,they stay')} on the "
            "to-do list until you forfeit or reschedule "
            f"{pluralize(n, 'it,them')}.",
        )
    else:
        checks.ok(label)


def _bye_name(preview, drawn) -> str | None:
    """Who the bye sentence names: the team in the preview's bye row, which the host may have
    swapped; without a preview (a failed check), the team the draw gives the bye."""
    if preview is not None:
        bye_match = next((m for m in preview.proposal.matches if m.is_bye), None)
        drawn = preview.proposal.team_at(bye_match.home_seat) if bye_match else None
    return drawn.name if drawn is not None else None


def build_next_round_plan(stage, edits=None, edit_error="") -> NextRoundPlan:
    """Pure read: the canonical "can the next Swiss round be generated now?" predicate."""
    config = getattr(stage, "soccer_config", None)
    rounds_max = config.swiss_rounds if config is not None else None

    # Not ``edits or``: edits that only carry the answer about pairs set by hand are falsy.
    edits = edits if edits is not None else FixtureEdits()
    roster, roster_error = roster_for_checks(stage, edits)
    active_ids = {row.team.pk for row in roster}
    # Withdrawn teams won't be paired, so hide them; ranks stay absolute (gaps are intended).
    active_rows = [row for row in standings.compute(stage) if row.team.pk in active_ids]
    active = len(roster)
    # Rounds planned ahead (pairing pending) are not generated yet.
    current = (
        StageRound.objects.filter(stage=stage, paired_at__isnull=False)
        .order_by("-index")
        .values_list("index", flat=True)
        .first()
    ) or 0
    target = current + 1
    needs_bye = active >= 2 and active % 2 == 1
    bye = None
    if needs_bye:
        bye = select_bye(
            _rank_roster(stage, roster, first_round=current == 0),
            prior_bye_team_ids=prior_bye_team_ids(stage),
        )

    checks = Checklist()
    if edit_error or roster_error:
        checks.fail("Edits", edit_error or roster_error)
    checks.check(
        stage.stage_type == STAGE_TYPE_SWISS,
        "Stage is Swiss",
        fail_detail="This action only applies to Swiss stages.",
    )
    checks.check(
        rounds_max is not None,
        "Number of Swiss rounds",
        f"{rounds_max} rounds planned.",
        "Set how many Swiss rounds the stage should run — edit the stage to choose a number.",
        **edit_stage_fix(stage, _CONFIRM_URL_NAME),
    )
    checks.check(
        active >= 2,
        "At least 2 active teams",
        f"{active} active",
        "Swiss needs 2+ active teams.",
        **manage_teams_fix(stage),
    )
    checks.check(
        current >= 1,
        "Round 1 has been generated",
        fail_detail="Generate round 1 from Fixtures first.",
        **fix_link(stage, "tournament:stage_generate_fixtures_confirm", "Generate round 1"),
    )
    _previous_round_check(stage, target, checks)
    if rounds_max is not None:
        # The stage form rejects swiss_rounds above max_rounds_for(active), so the edit
        # link only helps below that cap (and the cap needs 2+ active teams to exist).
        can_raise = active >= 2 and rounds_max < max_rounds_for(active)
        checks.check(
            target <= rounds_max,
            "Within max rounds",
            f"Generating round {target} of {rounds_max}.",
            f"Round {target} exceeds configured max of {rounds_max}."
            if can_raise or active < 2
            else (
                f"This stage has already played the most Swiss rounds its current "
                f"{active} teams allow ({max_rounds_for(active)})."
            ),
            **(edit_stage_fix(stage, _CONFIRM_URL_NAME) if can_raise else {}),
        )
    if needs_bye:
        # The bye alert already names the recipient; this row only says one exists.
        checks.check(
            bye is not None,
            "Bye candidate available",
            "An eligible bye recipient is available.",
            "Every active team has already received a bye; finish the stage early or drop a team.",
            **manage_teams_fix(stage),
        )

    hand_set = hand_set_rows(stage, target) if checks.passes else []
    asks = bool(hand_set) and not edits.hand_set
    preview = build_preview(stage, edits, checks) if checks.passes and not asks else None
    if preview is not None:
        # Around pairs set by hand the bye can go to another team than the lowest ranked.
        bye_match = next((m for m in preview.proposal.matches if m.is_bye), None)
        bye = preview.proposal.team_at(bye_match.home_seat) if bye_match else None

    return NextRoundPlan(
        preview=preview,
        hand_set=hand_set,
        hand_set_answer=edits.hand_set if hand_set else "",
        stage_name=stage.name,
        current_round_index=current,
        target_round_index=target,
        swiss_rounds_max=rounds_max,
        active_entry_count=active,
        predicted_match_count=(active + 1) // 2 if active >= 2 else 0,
        bye_recipient_name=_bye_name(preview, bye),
        top_standings=[
            _StandingsLine(rank=row.rank, team_name=row.team.name, points=row.points)
            for row in active_rows[:3]
        ],
        preconditions=checks,
    )


class StageNextRoundView(StageActionView):
    template_name = "stage/swiss_next_round_confirm.html"
    title = "Generate next round"
    cancel_url_name = "soccer:stage_progress"
    post_url_name = "tournament:stage_next_round"
    page_url_name = "tournament:stage_next_round_confirm"

    def request_edits(self):
        params = self.request.POST if self.request.method == "POST" else self.request.GET
        return parse_edits(params)

    def build_plan(self):
        edits, error = self.request_edits()
        return build_next_round_plan(self.stage, edits, error)

    def get_submit_label(self, plan):
        return f"Generate round {plan.target_round_index}"

    def post(self, request, *args, **kwargs):
        stage = self.stage
        plan = self.build_plan()
        edits, _error = self.request_edits()
        if plan.asks_hand_set:
            # Pairs were set by hand and this POST does not say what to do with them (they
            # may have been set after the page was shown): ask, as the page does.
            return self.render_error(
                "Nothing was generated. Choose what to do with the pairs set by hand.", plan=plan
            )
        if not plan.can_run:
            # The disabled button is advisory; direct POSTs must still be refused.
            return self.render_error(
                "Submission blocked: see the failing precondition below.", plan=plan
            )
        try:
            round_ = generate_swiss_round(
                stage,
                actor=request.user,
                fingerprint=require_fingerprint(request.POST.get("fingerprint")),
                edits=edits,
                confirmed_kinds=confirmed_kinds(request.POST),
            )
        except FillNeedsConfirmation as exc:
            return self.render_error(
                "Nothing was generated.", plan=plan, fill_confirm=fill_confirm_context(exc)
            )
        except ValidationError as exc:
            # A plain ValidationError (not the domain FixtureGenerationError) is a
            # generator bug, e.g. from Match.save(); log it but still re-render.
            if not isinstance(exc, FixtureGenerationError):
                logger.error(
                    "Unexpected ValidationError generating Swiss round for stage %s (pk=%s): %r",
                    stage.name,
                    stage.pk,
                    exc,
                    exc_info=True,
                )
            return self.render_error(first_message_of(exc))
        except IntegrityError as exc:
            # Never show raw DB errors to the user; they can leak schema details.
            logger.error(
                "IntegrityError generating Swiss round for stage %s (pk=%s): %r",
                stage.name,
                stage.pk,
                exc,
                exc_info=True,
            )
            return self.render_error(
                "A database integrity error occurred while generating the round. The stage "
                "state appears corrupted; please ask the site administrators to look at this stage before "
                "retrying."
            )
        # The written rows include the bye row; the host counts the matches in the table.
        byes = round_.matches.filter(is_bye=True).count()
        played = max(0, generated_match_count(round_) - byes)
        message = f"Generated round {round_.index} with {match_count(played)}"
        message += f" and {byes} bye{pluralize(byes)}." if byes else "."
        if deleted := getattr(round_, DELETED_ROW_COUNT_ATTR, 0):
            message += (
                f" {deleted} planned match{pluralize(deleted, 'es')} no longer needed "
                f"{pluralize(deleted, 'was,were')} deleted."
            )
        if unassigned := getattr(round_, UNASSIGNED_REFEREE_COUNT_ATTR, 0):
            message += (
                f" {unassigned} referee{pluralize(unassigned)} "
                f"{pluralize(unassigned, 'was,were')} unassigned (conflict of interest "
                f"with a paired team); those matches need a referee."
            )
        if needs_slot := getattr(round_, NEEDS_SLOT_COUNT_ATTR, 0):
            message += (
                f" {needs_slot} pairing{pluralize(needs_slot)} need{pluralize(needs_slot, 's,')} "
                "a slot."
            )
        self.flash_autoplace_link(message, "Schedule these matches.")
        return redirect(self.url("soccer:stage_progress"))
