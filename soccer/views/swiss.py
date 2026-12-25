"""Swiss next-round action (``schedule.edit``): the Generate page of the round after the last one."""

import logging
from dataclasses import dataclass, field
from typing import NamedTuple

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.shortcuts import redirect
from django.template.defaultfilters import pluralize

from core.models import StageRound
from core.text import counted
from core.web.actions import (
    Checklist,
    edit_stage_fix,
    fix_link,
    manage_teams_fix,
)
from soccer.fixtures.swiss import (
    previous_round_status,
    prior_bye_team_ids,
    rank_roster,
    select_bye,
)
from soccer.models import STAGE_TYPE_SWISS, max_rounds_for
from soccer.results import standings
from soccer.views.fixture_preview import PreviewedPlan, build_preview, edits_and_roster
from soccer.views.fixtures import StageGenerateFixturesView

logger = logging.getLogger(__name__)


class _StandingsLine(NamedTuple):
    rank: int
    team_name: str
    points: int


@dataclass(kw_only=True)
class NextRoundPlan(PreviewedPlan):
    stage_name: str
    current_round_index: int
    target_round_index: int
    swiss_rounds_max: int | None
    active_entry_count: int
    bye_recipient_name: str | None = None
    top_standings: list[_StandingsLine] = field(default_factory=list)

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
                self.preview.proposal.match_count if self.preview else "—",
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
            f"Round {prev.previous_index} has {prev.outstanding} scheduled "
            f"match{pluralize(prev.outstanding, 'es')} outstanding.",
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


def build_next_round_plan(stage, params=None) -> NextRoundPlan:
    """Pure read: the preconditions and the proposal for the next Swiss round, with the hand
    edits in the request parameters ``params`` applied."""
    config = getattr(stage, "soccer_config", None)
    rounds_max = config.swiss_rounds if config is not None else None

    checks = Checklist()
    edits, roster = edits_and_roster(stage, params, checks)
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
            rank_roster(stage, roster, first_round=current == 0),
            prior_bye_team_ids=prior_bye_team_ids(stage),
        )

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

    preview = build_preview(stage, edits, checks)
    if preview is not None:  # the pairing can need another bye than the lowest-ranked team
        bye = preview.proposal.team_at("bye")

    return NextRoundPlan(
        preview=preview,
        stage_name=stage.name,
        current_round_index=current,
        target_round_index=target,
        swiss_rounds_max=rounds_max,
        active_entry_count=active,
        bye_recipient_name=bye.name if bye is not None else None,
        top_standings=[
            _StandingsLine(rank=row.rank, team_name=row.team.name, points=row.points)
            for row in active_rows[:3]
        ],
        preconditions=checks,
    )


class StageNextRoundView(StageGenerateFixturesView):
    template_name = "stage/swiss_next_round_confirm.html"
    title = "Generate next round"
    error_title = ""
    cancel_url_name = "soccer:stage_progress"
    post_url_name = "tournament:stage_next_round"
    page_url_name = _CONFIRM_URL_NAME

    def build_plan(self):
        return build_next_round_plan(self.stage, self.edit_params)

    def get_submit_label(self, plan):
        return f"Generate round {plan.target_round_index}"

    def post(self, request, *args, **kwargs):
        stage = self.stage
        plan = self.build_plan()
        if not plan.can_run:
            # The disabled button is advisory; direct POSTs must still be refused.
            return self.render_error(
                "Submission blocked: see the failing precondition below.", plan=plan
            )
        try:
            return super().post(request, *args, **kwargs)
        except (ValidationError, IntegrityError) as exc:
            # Not the domain FixtureGenerationError, which is answered above: a generator bug,
            # e.g. from Match.save(); log it but still re-render.
            logger.exception(
                "Unexpected %s generating Swiss round for stage %s (pk=%s): %r",
                type(exc).__name__,
                stage.name,
                stage.pk,
                exc,
            )
            if isinstance(exc, ValidationError):
                return self.render_error(exc.messages[0])
            # Never show raw DB errors to the user; they can leak schema details.
            return self.render_error(
                "A database integrity error occurred while generating the round. The stage "
                "state appears corrupted; please ask the site administrators to look at this stage before "
                "retrying."
            )

    def generated(self, written):
        # The written rows include the bye row; the host counts the matches in the table.
        byes = sum(match.is_bye for match in written)
        played = counted(len(written) - byes, "match", "matches")
        message = f"Generated round {written.round.index} with {played}"
        message += f" and {byes} bye{pluralize(byes)}." if byes else "."
        if deleted := len(written.deleted):
            message += (
                f" {deleted} planned match{pluralize(deleted, 'es')} no longer needed "
                f"{pluralize(deleted, 'was,were')} deleted."
            )
        if unassigned := written.unassigned:
            message += (
                f" {unassigned} referee{pluralize(unassigned)} "
                f"{pluralize(unassigned, 'was,were')} unassigned (conflict of interest "
                f"with a paired team); those matches need a referee."
            )
        if needs_slot := written.needs_slot:
            message += (
                f" {needs_slot} pairing{pluralize(needs_slot)} need{pluralize(needs_slot, 's,')} "
                "a slot."
            )
        self.flash_autoplace_link(message)
        return redirect(self.url("soccer:stage_progress"))
