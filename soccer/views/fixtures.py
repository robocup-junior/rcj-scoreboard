"""Fixture generation (``schedule.edit``): confirm page with a per-stage-type plan, POST runs the generator."""

from collections import Counter
from dataclasses import dataclass

from django.shortcuts import redirect
from django.template.defaultfilters import pluralize

from core.text import counted
from core.web.actions import (
    Checklist,
    StageActionView,
    edit_stage_fix,
    fix_link,
    manage_teams_fix,
    stage_type_label,
)
from soccer.fixtures.common import FixtureGenerationError, group_sort_key
from soccer.fixtures.edits import FixtureEdits
from soccer.fixtures.fill_checks import FillNeedsConfirmation
from soccer.fixtures.generate import generate_fixtures
from soccer.fixtures.proposal import require_fingerprint
from soccer.fixtures.single_elim import (
    bracket_specs,
    drawn_matches,
    plan_single_elim,
    team_count_problem,
)
from soccer.models import (
    KNOCKOUT_BRACKET,
    KNOCKOUT_SIZES,
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
    knockout_choices,
    knockout_label,
)
from soccer.schedule import warnings as registry
from soccer.views.fixture_preview import (
    PreviewedPlan,
    build_preview,
    edits_and_roster,
    fill_confirm_context,
)


@dataclass(kw_only=True)
class FixturePlan(PreviewedPlan):
    stage_type_display: str
    active_entry_count: int = 0
    #: The matches it would create when there is no preview to count them in.
    match_count: int | None = None

    @property
    def summary(self):
        proposal = self.preview.proposal if self.preview else None
        matches = proposal.match_count if proposal else self.match_count
        text = "—" if matches is None else str(matches)
        if proposal and (rounds := proposal.round_count):
            text += f" · {rounds} round{pluralize(rounds)}"
        rows = [
            ("Stage type", self.stage_type_display),
            ("Active entries", self.active_entry_count),
            ("Matches to create", text),
        ]
        if proposal and (proposal.fills_count or proposal.dropped):
            # Rows planned ahead: filled by label (they keep their time, table and referees).
            rows[2] = ("Matches", text)
            rows.append(("Planned rows filled", proposal.fills_count))
            if proposal.dropped:
                rows.append(("Planned rows deleted", ", ".join(proposal.dropped_notes)))
        return rows


_CONFIRM_URL_NAME = "tournament:stage_generate_fixtures_confirm"


def _check_round_robin(stage, config, group_sizes, checks):
    legs = config.rr_legs if config else None
    if legs is None:
        checks.fail(
            "Round-robin format",
            "Set how many times each pair should play — edit the stage to "
            "enter its number of legs (1 single, 2 double, 3 triple).",
            **edit_stage_fix(stage, _CONFIRM_URL_NAME),
        )
    else:
        checks.ok(
            "Round-robin format",
            "Single round-robin (each pair plays once)."
            if legs == 1
            else "Double round-robin (each pair plays twice — home and away)."
            if legs == 2
            else f"{legs} legs (each pair plays {legs} times, home and away swap every leg).",
        )

    # Enumerate declared groups (any status): the generator rejects a group whose
    # entries are all withdrawn, so it must surface here as a failing row.
    declared = list(stage.entries.values_list("group", flat=True).distinct().order_by("group"))
    if not declared:
        checks.fail(
            "At least one active entry", "Add teams to this stage first.", **manage_teams_fix(stage)
        )
    for group in sorted(declared, key=group_sort_key):
        size = group_sizes.get(group, 0)
        label = f"Group {group}" if group is not None else "Ungrouped"
        if size == 0:
            checks.fail(
                label, "No active teams in this group (all withdrawn).", **manage_teams_fix(stage)
            )
        elif size == 1:
            checks.warn(label, "Only 1 entry; 0 matches will be generated for this group.")
        else:
            checks.ok(label, f"{size} entries")
    if group_sizes and all(size < 2 for size in group_sizes.values()):
        checks.fail(
            "At least 2 active teams in a group",
            "Round-robin needs 2+ active teams in a group; 0 matches would be generated.",
        )


def _check_swiss(stage, config, group_sizes, checks):
    active = sum(group_sizes.values())
    rounds = config.swiss_rounds if config else None
    checks.check(
        rounds is not None,
        "Number of Swiss rounds",
        f"{rounds} rounds planned; this action generates round 1.",
        "Set how many Swiss rounds the stage should run — edit the stage to choose a number.",
        **edit_stage_fix(stage, _CONFIRM_URL_NAME),
    )
    enough = checks.check(
        active >= 2,
        "At least 2 active teams",
        f"{active} entries",
        "Swiss needs 2+ active teams.",
        **manage_teams_fix(stage),
    )
    if enough and active % 2:
        checks.warn(
            "Odd team count", "One auto-bye will be created and auto-completed for this round."
        )


def _size_options():
    return ", ".join(label for _, label in knockout_choices())


def _check_single_elim(stage, config, group_sizes, checks):
    active = sum(group_sizes.values())
    size = config.se_bracket_size if config else None
    if size is None:
        checks.fail(
            "Bracket size",
            f"Set what the knockout starts with on the stage: {_size_options()}.",
            **edit_stage_fix(stage, _CONFIRM_URL_NAME),
        )
        return
    checks.ok("Bracket size", knockout_label(config.knockout_format, size))
    problem = team_count_problem(config.knockout_format, active, size)
    checks.check(
        problem is None,
        "Active entries within bracket",
        f"{active} / {size}",
        problem,
        **manage_teams_fix(stage),
    )


_CHECKS = {
    STAGE_TYPE_ROUND_ROBIN: _check_round_robin,
    STAGE_TYPE_SWISS: _check_swiss,
    STAGE_TYPE_SINGLE_ELIM: _check_single_elim,
}

_EXISTING_MATCHES_DETAIL = {
    STAGE_TYPE_SWISS: "{n} match(es) exist; round-2+ generation uses a separate action. "
    "Delete all matches of this stage to generate again from round 1.",
}


def build_plan(stage, params=None) -> FixturePlan:
    """Pure read: the preconditions and the proposal for ``stage``, with the hand edits in the
    request parameters ``params`` applied."""
    if stage.stage_type not in _CHECKS:
        plan = FixturePlan(stage_type_display=stage_type_label(stage) or stage.stage_type)
        plan.preconditions.fail(
            "Supported stage type", f"stage_type={stage.stage_type!r} is not recognised."
        )
        return plan

    checks = Checklist()
    edits, roster = edits_and_roster(stage, params, checks)
    group_sizes = Counter(row.group for row in roster)
    _CHECKS[stage.stage_type](stage, getattr(stage, "soccer_config", None), group_sizes, checks)
    existing = drawn_matches(stage).count()
    detail = _EXISTING_MATCHES_DETAIL.get(
        stage.stage_type,
        "{n} match(es) already exist; delete all matches of this stage to generate again.",
    )
    checks.check(
        existing == 0,
        "No existing matches",
        fail_detail=detail.format(n=existing),
        **fix_link(stage, "tournament:stage_unfreeze", "Delete all matches of this stage"),
    )
    return FixturePlan(
        stage_type_display=stage_type_label(stage),
        active_entry_count=len(roster),
        preview=build_preview(stage, edits, checks),
        preconditions=checks,
    )


class StageGenerateFixturesView(StageActionView):
    template_name = "stage/generate_fixtures_confirm.html"
    title = "Generate fixtures"
    error_title = "Generation failed."
    submit_label = "Generate"
    post_url_name = _CONFIRM_URL_NAME

    @property
    def edit_params(self):
        """The request parameters that carry the hand edits."""
        return self.request.POST if self.request.method == "POST" else self.request.GET

    def build_plan(self):
        return build_plan(self.stage, self.edit_params)

    def post(self, request, *args, **kwargs):
        try:
            written = generate_fixtures(
                self.stage,
                actor=request.user,
                edits=FixtureEdits.from_params(request.POST),
                fingerprint=require_fingerprint(request.POST.get("fingerprint")),
                confirmed_kinds=registry.confirmed_from_post(request.POST),
            )
        except FillNeedsConfirmation as exc:
            return self.render_error(
                "Nothing was generated.", fill_confirm=fill_confirm_context(exc)
            )
        except FixtureGenerationError as exc:
            # A stale proposal too: the page shows the current preview, whose fingerprint the
            # next POST confirms.
            return self.render_error(exc.messages[0])
        return self.generated(written)

    def generated(self, written):
        """The response after a commit; the Advance wizard continues to its Placement step."""
        fixtures_url = f"{self.url('tournament:entry_list')}#fixtures"
        self.flash_autoplace_link(
            f"Generated {counted(len(written), 'match', 'matches')}. {written.notes()}".rstrip(),
            fixtures_url=fixtures_url,
        )
        return redirect(fixtures_url)


def build_plan_ahead(stage) -> FixturePlan:
    """Pure read: can the knockout bracket be planned before its teams are known?"""
    config = getattr(stage, "soccer_config", None)
    checks = Checklist()
    checks.check(
        stage.stage_type == STAGE_TYPE_SINGLE_ELIM,
        "Knockout stage",
        fail_detail="Only knockout stages are planned ahead; a Swiss stage plans its later "
        "rounds when round 1 is generated.",
    )
    size = config.se_bracket_size if config else None
    knockout_format = config.knockout_format if config else KNOCKOUT_BRACKET
    has_size = checks.check(
        size in KNOCKOUT_SIZES[knockout_format],
        "Bracket size",
        knockout_label(knockout_format, size) if size else "",
        f"Set what the knockout starts with on the stage: {_size_options()}.",
        **edit_stage_fix(stage, "tournament:stage_plan_fixtures_confirm"),
    )
    existing = Match.objects.filter(stage=stage).count()
    checks.check(
        existing == 0,
        "No existing matches",
        fail_detail=f"{existing} match(es) already exist.",
    )
    return FixturePlan(
        stage_type_display=stage_type_label(stage),
        match_count=len(bracket_specs(stage, config)) if has_size else None,
        active_entry_count=1,
        preconditions=checks,
    )


class StagePlanFixturesView(StageActionView):
    """Create the knockout bracket as pairing-pending rows, so it can be scheduled early."""

    template_name = "stage/generate_fixtures_confirm.html"
    title = "Plan the bracket"
    error_title = "Planning failed."
    submit_label = "Plan the bracket"
    post_url_name = "tournament:stage_plan_fixtures_confirm"

    def build_plan(self):
        return build_plan_ahead(self.stage)

    def post(self, request, *args, **kwargs):
        plan = self.build_plan()
        if not plan.can_run:
            return self.render_error("Submission blocked: see the failing precondition below.")
        try:
            rows = plan_single_elim(self.stage, actor=request.user)
        except FixtureGenerationError as exc:
            return self.render_error(exc.messages[0])
        self.flash_autoplace_link(
            f"Planned {counted(len(rows), 'match', 'matches')} with no teams yet.",
            fixtures_url=f"{self.url('tournament:entry_list')}#fixtures",
        )
        return redirect(f"{self.url('tournament:entry_list')}#fixtures")
