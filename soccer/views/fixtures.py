"""Fixture generation (``schedule.edit``): confirm page with a per-stage-type plan, POST runs the generator."""

from collections import Counter
from dataclasses import dataclass

from django.shortcuts import redirect
from django.template.defaultfilters import pluralize
from django.urls import reverse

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
    seated_by_hand,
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

    @property
    def fingerprint(self) -> str:
        return self.preview.fingerprint if self.preview else ""


_CONFIRM_URL_NAME = "tournament:stage_generate_fixtures_confirm"


def _plan_round_robin(stage, config, group_sizes, checks):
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
        "Number of Swiss rounds",
        f"{rounds} rounds planned; this action generates round 1.",
        "Set how many Swiss rounds the stage should run — edit the stage to choose a number.",
        **edit_stage_fix(stage, _CONFIRM_URL_NAME),
    )
    if checks.check(
        active >= 2,
        "At least 2 active teams",
        f"{active} entries",
        "Swiss needs 2+ active teams.",
        **manage_teams_fix(stage),
    ):
        if active % 2:
            checks.warn(
                "Odd team count",
                "One auto-bye will be created and auto-completed for this round.",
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


def _size_options():
    return ", ".join(label for _, label in knockout_choices())


def _plan_single_elim(stage, config, group_sizes, checks):
    active = sum(group_sizes.values())
    size = config.se_bracket_size if config else None
    if size is None:
        checks.fail(
            "Bracket size",
            f"Set what the knockout starts with on the stage: {_size_options()}.",
            **edit_stage_fix(stage, _CONFIRM_URL_NAME),
        )
        return 0, None
    knockout_format = config.knockout_format
    supported = _SIZES_BY_FORMAT.get(knockout_format, ())
    if size not in supported:
        checks.fail(
            "Bracket size",
            f"A {size}-team {knockout_format.replace('_', ' ')} isn't supported. "
            f"Pick one of: {_size_options()}.",
            **edit_stage_fix(stage, _CONFIRM_URL_NAME),
        )
        return 0, None
    checks.ok("Bracket size", knockout_label(knockout_format, size))

    label = "Active entries within bracket"
    teams = manage_teams_fix(stage)
    if active == 0:
        checks.fail(label, "No active teams; add teams first.", **teams)
    elif active == 1:
        checks.fail(label, "Single-elim needs at least 2 teams.", **teams)
    elif active > size:
        checks.fail(
            label,
            f"{active} teams exceed {knockout_label(knockout_format, size)}; widen the bracket "
            "or withdraw teams.",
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

_EXISTING_MATCHES_DETAIL = {
    STAGE_TYPE_SWISS: "{n} match(es) exist; round-2+ generation uses a separate action. "
    "Delete all matches of this stage to generate again from round 1.",
}


def build_plan(stage, edits=None, edit_error="") -> FixturePlan:
    """Pure read: preconditions and predicted counts for ``stage``, with hand ``edits`` applied."""
    if stage.stage_type not in _PLANNERS:
        plan = FixturePlan(stage_type_display=stage_type_label(stage) or stage.stage_type)
        plan.preconditions.fail(
            "Supported stage type", f"stage_type={stage.stage_type!r} is not recognised."
        )
        return plan

    planner = _PLANNERS[stage.stage_type]
    checks = Checklist()
    edits = edits or FixtureEdits()
    roster, roster_error = roster_for_checks(stage, edits)
    group_sizes = Counter(row.group for row in roster)
    if edit_error or roster_error:
        checks.fail("Edits", edit_error or roster_error)
    matches, rounds = planner(stage, getattr(stage, "soccer_config", None), group_sizes, checks)
    # A knockout planned ahead is filled in by Generate, so its rows are not "existing".
    rows = list(Match.objects.filter(stage=stage).select_related("home_team", "away_team"))
    existing = [m for m in rows if not is_planned_row(m)]
    by_hand = [m for m in existing if seated_by_hand(m)]
    if by_hand and len(by_hand) == len(existing):
        _planned_bracket_holds_teams(stage, by_hand, checks)
    else:
        detail = _EXISTING_MATCHES_DETAIL.get(
            stage.stage_type,
            "{n} match(es) already exist; delete all matches of this stage to generate again.",
        )
        checks.check(
            not existing,
            "No existing matches",
            fail_detail=detail.format(n=len(existing)),
            **fix_link(stage, "tournament:stage_unfreeze", "Delete all matches of this stage"),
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


def _planned_bracket_holds_teams(stage, by_hand, checks):
    """A bracket planned ahead with a team already in a seat: say why Generate stops and how
    to go on. (Generate seeds every seat from the team list, so it has no pair to keep.)"""
    seats = "; ".join(
        f"{m.code} ({', '.join(getattr(m, f'{side}_team').name for side in seated_by_hand(m))})"
        for m in by_hand
    )
    first = by_hand[0]
    checks.fail(
        "No team set by hand",
        f"This bracket was planned ahead and already holds {'teams' if len(by_hand) > 1 else 'a team'}"
        f" set by hand: {seats}. Generate seeds every seat of the bracket from the team list, "
        "so it cannot run while a seat is taken. On the match page, under Teams, pick "
        "“No team” for that seat and press Change teams. Then generate, and seat the team "
        "where you want it by swapping it in the pairings Generate shows.",
        fix_url=reverse(
            "soccer:match_edit",
            kwargs={"slug": stage.league.tournament.slug, "number": first.number},
        ),
        fix_label=f"Open {first.code}",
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
    title = "Generate fixtures"
    error_title = "Generation failed."
    submit_label = "Generate"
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
                "Nothing was generated.", fill_confirm=fill_confirm_context(exc)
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
            f"Generated {match_count(generated_match_count(result))}."
            + (f" {notes}" if notes else ""),
            "Schedule these matches.",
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
    supported = _SIZES_BY_FORMAT.get(knockout_format, ())
    checks.check(
        size in supported,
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
            return self.render_error(first_message_of(exc))
        self.flash_autoplace_link(
            f"Planned {match_count(len(rows))} with no teams yet.",
            "Schedule these matches.",
            fixtures_url=f"{self.url('tournament:entry_list')}#fixtures",
        )
        return redirect(f"{self.url('tournament:entry_list')}#fixtures")
