"""Swiss next-round action (``schedule.edit``): confirm page, then ``generate_swiss_round`` on POST."""

import logging
from dataclasses import dataclass, field
from typing import NamedTuple

from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.shortcuts import redirect
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext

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
from soccer.fixtures.edits import FixtureEdits
from soccer.fixtures.proposal import require_fingerprint
from soccer.fixtures.swiss import _rank_roster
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

__all__ = ["StageNextRoundView", "build_next_round_plan"]  # not translated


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

    @property
    def fingerprint(self) -> str:
        return self.preview.fingerprint if self.preview else ""

    @property
    def top_standings_has_results(self) -> bool:
        """Hide the preview before any result: every team would read ``0 pts``."""
        return any(row.points > 0 for row in self.top_standings)

    @property
    def summary(self):
        return [
            (_("Stage"), _("%(stage)s · Swiss") % {"stage": self.stage_name}),
            (
                _("Current round"),
                _("%(round)s of %(total)s")
                % {
                    "round": self.current_round_index or "—",
                    "total": self.swiss_rounds_max or "?",
                },
            ),
            (_("Target round"), self.target_round_index),
            (_("Active teams"), self.active_entry_count),
            (
                _("Matches to create"),
                self.preview.proposal.match_count if self.preview else self.predicted_match_count,
            ),
        ]


_CONFIRM_URL_NAME = "tournament:stage_next_round_confirm"


def _previous_round_check(stage, target_round_index, checks):
    prev = previous_round_status(stage, target_round_index)
    if prev.state == "none":
        return  # "Round 1 has been generated" already covers it.
    label = _("Previous round complete")
    if prev.state == "empty":
        checks.fail(
            label,
            _(
                "Round %(round)s has no matches; the round row appears to be "
                "hand-created. Ask the site administrators to fix this round."
            )
            % {"round": prev.previous_index},
        )
    elif prev.state == "incomplete":
        checks.fail(
            label,
            ngettext(
                "Round %(round)s has %(count)s scheduled match outstanding.",
                "Round %(round)s has %(count)s scheduled matches outstanding.",
                prev.outstanding,
            )
            % {"round": prev.previous_index, "count": prev.outstanding},
            **fix_link(stage, "soccer:stage_progress", _("Open stage progress")),
        )
    elif prev.withdrawn_open:
        n = prev.withdrawn_open
        checks.ok(
            label,
            ngettext(
                "%(count)s match of withdrawn teams in round %(round)s is still open; it stays on "
                "the to-do list until you forfeit or reschedule it.",
                "%(count)s matches of withdrawn teams in round %(round)s are still open; they stay "
                "on the to-do list until you forfeit or reschedule them.",
                n,
            )
            % {"count": n, "round": prev.previous_index},
        )
    else:
        checks.ok(label)


def build_next_round_plan(stage, edits=None, edit_error="") -> NextRoundPlan:
    """Pure read: the canonical "can the next Swiss round be generated now?" predicate."""
    config = getattr(stage, "soccer_config", None)
    rounds_max = config.swiss_rounds if config is not None else None

    roster, roster_error = roster_for_checks(stage, edits or FixtureEdits())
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
        checks.fail(_("Edits"), edit_error or roster_error)
    checks.check(
        stage.stage_type == STAGE_TYPE_SWISS,
        _("Stage is Swiss"),
        fail_detail=_("This action only applies to Swiss stages."),
    )
    checks.check(
        rounds_max is not None,
        _("Number of Swiss rounds"),
        ngettext("%(count)s round planned.", "%(count)s rounds planned.", rounds_max or 0)
        % {"count": rounds_max},
        _("Set how many Swiss rounds the stage should run — edit the stage to choose a number."),
        **edit_stage_fix(stage, _CONFIRM_URL_NAME),
    )
    checks.check(
        active >= 2,
        _("At least 2 active teams"),
        _("%(count)s active") % {"count": active},
        _("Swiss needs 2+ active teams."),
        **manage_teams_fix(stage),
    )
    checks.check(
        current >= 1,
        _("Round 1 has been generated"),
        fail_detail=_("Generate round 1 from Fixtures first."),
        **fix_link(stage, "tournament:stage_generate_fixtures_confirm", _("Generate round 1")),
    )
    _previous_round_check(stage, target, checks)
    if rounds_max is not None:
        # The stage form rejects swiss_rounds above max_rounds_for(active), so the edit
        # link only helps below that cap (and the cap needs 2+ active teams to exist).
        can_raise = active >= 2 and rounds_max < max_rounds_for(active)
        checks.check(
            target <= rounds_max,
            _("Within max rounds"),
            _("Generating round %(round)s of %(total)s.") % {"round": target, "total": rounds_max},
            _("Round %(round)s exceeds configured max of %(total)s.")
            % {"round": target, "total": rounds_max}
            if can_raise or active < 2
            else _(
                "This stage has already played the most Swiss rounds its current "
                "%(teams)s teams allow (%(total)s)."
            )
            % {"teams": active, "total": max_rounds_for(active)},
            **(edit_stage_fix(stage, _CONFIRM_URL_NAME) if can_raise else {}),
        )
    if needs_bye:
        # The bye alert already names the recipient; this row only says one exists.
        checks.check(
            bye is not None,
            _("Bye candidate available"),
            _("An eligible bye recipient is available."),
            _(
                "Every active team has already received a bye; finish the stage early or drop a team."
            ),
            **manage_teams_fix(stage),
        )

    preview = build_preview(stage, edits or FixtureEdits(), checks) if checks.passes else None

    return NextRoundPlan(
        preview=preview,
        stage_name=stage.name,
        current_round_index=current,
        target_round_index=target,
        swiss_rounds_max=rounds_max,
        active_entry_count=active,
        predicted_match_count=(active + 1) // 2 if active >= 2 else 0,
        bye_recipient_name=bye.name if bye is not None else None,
        top_standings=[
            _StandingsLine(rank=row.rank, team_name=row.team.name, points=row.points)
            for row in active_rows[:3]
        ],
        preconditions=checks,
    )


class StageNextRoundView(StageActionView):
    template_name = "stage/swiss_next_round_confirm.html"
    title = gettext_lazy("Generate next round")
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
        return _("Generate round %(round)s") % {"round": plan.target_round_index}

    def post(self, request, *args, **kwargs):
        stage = self.stage
        plan = self.build_plan()
        edits, _error = self.request_edits()
        if not plan.can_run:
            # The disabled button is advisory; direct POSTs must still be refused.
            return self.render_error(
                _("Submission blocked: see the failing precondition below."), plan=plan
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
                _("Nothing was generated."), plan=plan, fill_confirm=fill_confirm_context(exc)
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
                _(
                    "A database integrity error occurred while generating the round. The stage "
                    "state appears corrupted; please ask the site administrators to look at this stage before "
                    "retrying."
                )
            )
        # The written rows include the bye row; the host counts the matches in the table.
        byes = round_.matches.filter(is_bye=True).count()
        played = max(0, generated_match_count(round_) - byes)
        values = {"round": round_.index, "matches": match_count(played), "count": byes}
        if byes:
            message = ngettext(
                "Generated round %(round)s with %(matches)s and %(count)s bye.",
                "Generated round %(round)s with %(matches)s and %(count)s byes.",
                byes,
            )
        else:
            message = _("Generated round %(round)s with %(matches)s.")
        message %= values
        if deleted := getattr(round_, DELETED_ROW_COUNT_ATTR, 0):
            message += " " + ngettext(
                "%(count)s planned match no longer needed was deleted.",
                "%(count)s planned matches no longer needed were deleted.",
                deleted,
            ) % {"count": deleted}
        if unassigned := getattr(round_, UNASSIGNED_REFEREE_COUNT_ATTR, 0):
            message += " " + ngettext(
                "%(count)s referee was unassigned (conflict of interest with a paired team); "
                "those matches need a referee.",
                "%(count)s referees were unassigned (conflict of interest with a paired team); "
                "those matches need a referee.",
                unassigned,
            ) % {"count": unassigned}
        if needs_slot := getattr(round_, NEEDS_SLOT_COUNT_ATTR, 0):
            message += " " + ngettext(
                "%(count)s pairing needs a slot.", "%(count)s pairings need a slot.", needs_slot
            ) % {"count": needs_slot}
        self.flash_autoplace_link(message, _("Schedule these matches."))
        return redirect(self.url("soccer:stage_progress"))
