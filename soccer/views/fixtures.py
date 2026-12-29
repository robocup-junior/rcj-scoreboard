"""Fixture generation (``schedule.edit``): confirm page with a per-stage-type plan, POST runs the generator."""

from collections import Counter
from dataclasses import dataclass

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
    stage_type_label,
)
from soccer.fixtures import (
    GENERATED_MATCH_COUNT_ATTR,
    FillNeedsConfirmation,
    FixtureGenerationError,
    StaleProposal,
    first_message_of,
    generate_fixtures,
    predict_single_elim_specs,
)
from soccer.fixtures.common import group_sort_key
from soccer.fixtures.edits import FixtureEdits
from soccer.fixtures.proposal import GeneratedBracket, require_fingerprint
from soccer.fixtures.single_elim import (
    bracket_round_count,
    is_planned_row,
    plan_single_elim,
    team_count_problem,
)
from soccer.models import (
    FINAL_THIRD_SIZE,
    KNOCKOUT_BRACKET,
    KNOCKOUT_FINAL_THIRD,
    KNOCKOUT_PAGE_PLAYOFF,
    KNOCKOUT_SINGLE_ROUND,
    PAGE_PLAYOFF_SIZES,
    SINGLE_ROUND_SIZES,
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SUPPORTED_SE_BRACKET_SIZES,
    Match,
    knockout_choices,
    knockout_label,
)
from soccer.views.fixture_preview import (
    PreviewData,
    build_preview,
    confirmed_kinds,
    fill_confirm_context,
    parse_edits,
    roster_for_checks,
)


@dataclass(kw_only=True)
class FixturePlan(ActionPlan):
    stage_type_display: str
    active_entry_count: int = 0
    predicted_match_count: int = 0
    predicted_round_count: int | None = None
    preview: PreviewData | None = None

    @property
    def can_run(self) -> bool:
        return self.active_entry_count > 0 and super().can_run

    @property
    def summary(self):
        proposal = self.preview.proposal if self.preview else None
        matches = proposal.match_count if proposal else self.predicted_match_count
        rounds = proposal.round_count if proposal else self.predicted_round_count
        text = str(matches)
        if rounds:
            text += " · " + ngettext("%(count)s round", "%(count)s rounds", rounds) % {
                "count": rounds
            }
        rows = [
            (_("Stage type"), self.stage_type_display),
            (_("Active entries"), self.active_entry_count),
            (_("Matches to create"), text),
        ]
        if proposal and (proposal.fills_count or proposal.dropped):
            # Rows planned ahead: filled by label (they keep their time, table and referees).
            rows[2] = (_("Matches"), text)
            rows.append((_("Planned rows filled"), proposal.fills_count))
            if proposal.dropped:
                rows.append((_("Planned rows deleted"), ", ".join(proposal.dropped_notes)))
        return rows

    @property
    def fingerprint(self) -> str:
        return self.preview.fingerprint if self.preview else ""


_CONFIRM_URL_NAME = "tournament:stage_generate_fixtures_confirm"


def _plan_round_robin(stage, config, group_sizes, checks):
    legs = config.rr_legs if config else None
    if legs is None:
        checks.fail(
            _("Round-robin format"),
            _(
                "Set how many times each pair should play — edit the stage to "
                "enter its number of legs (1 single, 2 double, 3 triple)."
            ),
            **edit_stage_fix(stage, _CONFIRM_URL_NAME),
        )
    else:
        checks.ok(
            _("Round-robin format"),
            _("Single round-robin (each pair plays once).")
            if legs == 1
            else _("Double round-robin (each pair plays twice — home and away).")
            if legs == 2
            else _(
                "%(count)s legs (each pair plays %(count)s times, home and away swap every leg)."
            )
            % {"count": legs},
        )

    # Enumerate declared groups (any status): the generator rejects a group whose
    # entries are all withdrawn, so it must surface here as a failing row.
    declared = list(stage.entries.values_list("group", flat=True).distinct().order_by("group"))
    if not declared:
        checks.fail(
            _("At least one active entry"),
            _("Add teams to this stage first."),
            **manage_teams_fix(stage),
        )
    for group in sorted(declared, key=group_sort_key):
        size = group_sizes.get(group, 0)
        label = _("Group %(number)s") % {"number": group} if group is not None else _("Ungrouped")
        if size == 0:
            checks.fail(
                label,
                _("No active teams in this group (all withdrawn)."),
                **manage_teams_fix(stage),
            )
        elif size == 1:
            checks.warn(label, _("Only 1 entry; 0 matches will be generated for this group."))
        else:
            checks.ok(label, _("%(count)s entries") % {"count": size})
    if group_sizes and all(size < 2 for size in group_sizes.values()):
        checks.fail(
            _("At least 2 active teams in a group"),
            _("Round-robin needs 2+ active teams in a group; 0 matches would be generated."),
        )

    if legs is None:
        return 0, None
    matches = sum(legs * n * (n - 1) // 2 for n in group_sizes.values() if n >= 2)
    # Rounds are only well-defined for equal groups; Berger pads odd n to n+1 seats.
    sizes = set(group_sizes.values())
    if len(sizes) != 1:
        return matches, None
    size = sizes.pop()
    if size < 2:
        return matches, 0
    return matches, legs * (size if size % 2 else size - 1)


def _plan_swiss(stage, config, group_sizes, checks):
    active = sum(group_sizes.values())
    rounds = config.swiss_rounds if config else None
    checks.check(
        rounds is not None,
        _("Number of Swiss rounds"),
        _("%(count)s rounds planned; this action generates round 1.") % {"count": rounds},
        _("Set how many Swiss rounds the stage should run — edit the stage to choose a number."),
        **edit_stage_fix(stage, _CONFIRM_URL_NAME),
    )
    if checks.check(
        active >= 2,
        _("At least 2 active teams"),
        _("%(count)s entries") % {"count": active},
        _("Swiss needs 2+ active teams."),
        **manage_teams_fix(stage),
    ):
        if active % 2:
            checks.warn(
                _("Odd team count"),
                _("One auto-bye will be created and auto-completed for this round."),
            )
        return (active + 1) // 2, 1 if rounds else None
    return 0, None


# The se_bracket_size values each knockout format may store.
_SIZES_BY_FORMAT = {
    KNOCKOUT_BRACKET: SUPPORTED_SE_BRACKET_SIZES,
    KNOCKOUT_PAGE_PLAYOFF: PAGE_PLAYOFF_SIZES,
    KNOCKOUT_FINAL_THIRD: (FINAL_THIRD_SIZE,),
    KNOCKOUT_SINGLE_ROUND: SINGLE_ROUND_SIZES,
}

_FORMAT_WORDS = {
    KNOCKOUT_BRACKET: gettext_lazy("bracket"),
    KNOCKOUT_PAGE_PLAYOFF: gettext_lazy("page playoff"),
    KNOCKOUT_FINAL_THIRD: gettext_lazy("final third"),
    KNOCKOUT_SINGLE_ROUND: gettext_lazy("single round"),
}


def _size_options():
    return ", ".join(label for _value, label in knockout_choices())


def _plan_single_elim(stage, config, group_sizes, checks):
    active = sum(group_sizes.values())
    size = config.se_bracket_size if config else None
    if size is None:
        checks.fail(
            _("Bracket size"),
            _("Set what the knockout starts with on the stage: %(options)s.")
            % {"options": _size_options()},
            **edit_stage_fix(stage, _CONFIRM_URL_NAME),
        )
        return 0, None
    knockout_format = config.knockout_format
    supported = _SIZES_BY_FORMAT.get(knockout_format, ())
    if size not in supported:
        checks.fail(
            _("Bracket size"),
            _("A %(size)s-team %(format)s isn't supported. Pick one of: %(options)s.")
            % {
                "size": size,
                "format": _FORMAT_WORDS[knockout_format],
                "options": _size_options(),
            },
            **edit_stage_fix(stage, _CONFIRM_URL_NAME),
        )
        return 0, None
    checks.ok(_("Bracket size"), knockout_label(knockout_format, size))

    label = _("Active entries within bracket")
    teams = manage_teams_fix(stage)
    if active == 0:
        checks.fail(label, _("No active teams; add teams first."), **teams)
    elif active == 1:
        checks.fail(label, _("Single-elim needs at least 2 teams."), **teams)
    elif active > size:
        checks.fail(
            label,
            _("%(count)s teams exceed %(knockout)s; widen the bracket or withdraw teams.")
            % {"count": active, "knockout": knockout_label(knockout_format, size)},
            **teams,
        )
    elif too_few := team_count_problem(knockout_format, active, size):
        checks.fail(label, too_few, **teams)
    else:
        checks.ok(label, f"{active} / {size}")
        # Rounds come from the emitted specs: undersized brackets collapse early rounds.
        specs = predict_single_elim_specs(
            t=active,
            bracket_size=size,
            has_bronze=config.third_place_match,
            knockout_format=knockout_format,
        )
        return len(specs), bracket_round_count(spec.label for spec in specs)
    return 0, None


_PLANNERS = {
    STAGE_TYPE_ROUND_ROBIN: _plan_round_robin,
    STAGE_TYPE_SWISS: _plan_swiss,
    STAGE_TYPE_SINGLE_ELIM: _plan_single_elim,
}


def _existing_matches_detail(stage_type, count) -> str:
    if stage_type == STAGE_TYPE_SWISS:
        text = ngettext(
            "%(count)s match(es) exist; round-2+ generation uses a separate action. "
            "Delete all matches of this stage to generate again from round 1.",
            "%(count)s match(es) exist; round-2+ generation uses a separate action. "
            "Delete all matches of this stage to generate again from round 1.",
            count,
        )
    else:
        text = ngettext(
            "%(count)s match(es) already exist; delete all matches of this stage to generate again.",
            "%(count)s match(es) already exist; delete all matches of this stage to generate again.",
            count,
        )
    return text % {"count": count}


def build_plan(stage, edits=None, edit_error="") -> FixturePlan:
    """Pure read: preconditions and predicted counts for ``stage``, with hand ``edits`` applied."""
    if stage.stage_type not in _PLANNERS:
        plan = FixturePlan(stage_type_display=stage_type_label(stage) or stage.stage_type)
        plan.preconditions.fail(
            _("Supported stage type"),
            _("stage_type=%(type)s is not recognised.") % {"type": repr(stage.stage_type)},
        )
        return plan

    planner = _PLANNERS[stage.stage_type]
    checks = Checklist()
    edits = edits or FixtureEdits()
    roster, roster_error = roster_for_checks(stage, edits)
    group_sizes = Counter(row.group for row in roster)
    if edit_error or roster_error:
        checks.fail(_("Edits"), edit_error or roster_error)
    matches, rounds = planner(stage, getattr(stage, "soccer_config", None), group_sizes, checks)
    # A knockout planned ahead is filled in by Generate, so its rows are not "existing".
    existing = sum(not is_planned_row(m) for m in Match.objects.filter(stage=stage))
    checks.check(
        existing == 0,
        _("No existing matches"),
        fail_detail=_existing_matches_detail(stage.stage_type, existing),
        **fix_link(stage, "tournament:stage_unfreeze", _("Delete all matches of this stage")),
    )
    preview = build_preview(stage, edits, checks) if checks.passes else None
    return FixturePlan(
        stage_type_display=stage_type_label(stage),
        preview=preview,
        active_entry_count=sum(group_sizes.values()),
        predicted_match_count=matches,
        predicted_round_count=rounds,
        preconditions=checks,
    )


def generated_match_count(result) -> int:
    """Match count of a generator result (a match list, or a Swiss ``StageRound``).

    The Swiss generator stashes its count inside the transaction, so a concurrent
    unfreeze between commit and the flash can't under-report it.
    """
    if isinstance(result, StageRound):
        stashed = getattr(result, GENERATED_MATCH_COUNT_ATTR, None)
        return stashed if stashed is not None else result.matches.count()
    return len(result)


class StageGenerateFixturesView(StageActionView):
    template_name = "stage/generate_fixtures_confirm.html"
    title = gettext_lazy("Generate fixtures")
    error_title = gettext_lazy("Generation failed.")
    submit_label = gettext_lazy("Generate")
    post_url_name = _CONFIRM_URL_NAME

    def request_edits(self):
        params = self.request.POST if self.request.method == "POST" else self.request.GET
        return parse_edits(params)

    def build_plan(self):
        edits, error = self.request_edits()
        return build_plan(self.stage, edits, error)

    def post(self, request, *args, **kwargs):
        try:
            edits, error = self.request_edits()
            if error:
                return self.render_error(error)
            result = generate_fixtures(
                self.stage,
                actor=request.user,
                fingerprint=require_fingerprint(request.POST.get("fingerprint")),
                edits=edits,
                confirmed_kinds=confirmed_kinds(request.POST),
            )
        except FillNeedsConfirmation as exc:
            return self.render_error(
                _("Nothing was generated."), fill_confirm=fill_confirm_context(exc)
            )
        except StaleProposal as exc:
            # Re-render with the current preview; the new fingerprint confirms that one.
            return self.render_error(first_message_of(exc))
        except FixtureGenerationError as exc:
            return self.render_error(first_message_of(exc))
        return self.generated(result)

    def generated(self, result):
        """The response after a commit; the Advance wizard continues to its Placement step."""
        fixtures_url = f"{self.url('tournament:entry_list')}#fixtures"
        notes = result.notes() if isinstance(result, GeneratedBracket) else ""
        self.flash_autoplace_link(
            _("Generated %(matches)s.") % {"matches": match_count(generated_match_count(result))}
            + (f" {notes}" if notes else ""),
            _("Schedule these matches."),
            fixtures_url=fixtures_url,
        )
        return redirect(fixtures_url)


def build_plan_ahead(stage) -> FixturePlan:
    """Pure read: can the knockout bracket be planned before its teams are known?"""
    config = getattr(stage, "soccer_config", None)
    checks = Checklist()
    checks.check(
        stage.stage_type == STAGE_TYPE_SINGLE_ELIM,
        _("Knockout stage"),
        fail_detail=_(
            "Only knockout stages are planned ahead; a Swiss stage plans its later "
            "rounds when round 1 is generated."
        ),
    )
    size = config.se_bracket_size if config else None
    knockout_format = config.knockout_format if config else KNOCKOUT_BRACKET
    supported = _SIZES_BY_FORMAT.get(knockout_format, ())
    checks.check(
        size in supported,
        _("Bracket size"),
        knockout_label(knockout_format, size) if size else "",
        _("Set what the knockout starts with on the stage: %(options)s.")
        % {"options": _size_options()},
        **edit_stage_fix(stage, "tournament:stage_plan_fixtures_confirm"),
    )
    existing = Match.objects.filter(stage=stage).count()
    checks.check(
        existing == 0,
        _("No existing matches"),
        fail_detail=ngettext(
            "%(count)s match(es) already exist.", "%(count)s match(es) already exist.", existing
        )
        % {"count": existing},
    )
    predicted = 0
    if size in supported:
        predicted = len(
            predict_single_elim_specs(
                t=size,
                bracket_size=size,
                has_bronze=bool(config and config.third_place_match),
                knockout_format=knockout_format,
            )
        )
    return FixturePlan(
        stage_type_display=stage_type_label(stage),
        predicted_match_count=predicted,
        active_entry_count=1,
        preconditions=checks,
    )


class StagePlanFixturesView(StageActionView):
    """Create the knockout bracket as pairing-pending rows, so it can be scheduled early."""

    template_name = "stage/generate_fixtures_confirm.html"
    title = gettext_lazy("Plan the bracket")
    error_title = gettext_lazy("Planning failed.")
    submit_label = gettext_lazy("Plan the bracket")
    post_url_name = "tournament:stage_plan_fixtures_confirm"

    def build_plan(self):
        return build_plan_ahead(self.stage)

    def post(self, request, *args, **kwargs):
        plan = self.build_plan()
        if not plan.can_run:
            return self.render_error(_("Submission blocked: see the failing precondition below."))
        try:
            rows = plan_single_elim(self.stage, actor=request.user)
        except FixtureGenerationError as exc:
            return self.render_error(first_message_of(exc))
        self.flash_autoplace_link(
            _("Planned %(matches)s with no teams yet.") % {"matches": match_count(len(rows))},
            _("Schedule these matches."),
            fixtures_url=f"{self.url('tournament:entry_list')}#fixtures",
        )
        return redirect(f"{self.url('tournament:entry_list')}#fixtures")
