"""Host-facing fixture generation UI (#53).

One view, GET + POST on the same URL. GET renders a confirm page
with a per-stage-type precondition plan; POST dispatches through
``soccer.fixtures.generate_fixtures`` and either redirects to the
entries page or re-renders the confirm page with an inline error.

Precondition logic for each stage type lives in `_build_plan`; the
view is deliberately thin so the precondition rules are unit-testable
without a full HTTP round-trip.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import NamedTuple

from django.contrib import messages
from django.shortcuts import redirect, render
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.utils.html import escape
from django.utils.safestring import mark_safe
from django.views import View

from core.mixins import HostRequiredMixin, _StageScopedMixin
from core.models import StageEntry, StageRound
from core.stage_entry_views import _ConfirmPageMixin, _list_url
from soccer.fixtures import (
    GENERATED_MATCH_COUNT_ATTR,
    FixtureGenerationError,
    first_message_of,
    generate_fixtures,
    predict_single_elim_specs,
)
from soccer.fixtures.common import group_sort_key
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SUPPORTED_RR_LEGS,
    SUPPORTED_SE_BRACKET_SIZES,
    Match,
)

_FAIL = "fail"
_WARN = "warn"
_OK = "ok"


class _Precondition(NamedTuple):
    """One row in a confirm-page preconditions panel.

    Shared by the generate-fixtures, Swiss next-round, and auto-place
    confirm views; templates read ``label`` / ``status`` / ``detail``
    (and ``fix_url`` / ``fix_label`` where set).
    """

    label: str
    status: str  # _OK | _WARN | _FAIL
    detail: str
    # Optional "fix this" deep-link rendered next to a failing row so the
    # host can jump straight to the page that resolves it (used by the
    # auto-place confirm view only).
    fix_url: str | None = None
    fix_label: str | None = None


@dataclass
class _FixtureGenPlan:
    stage_type_display: str
    generator_name: str
    active_entry_count: int
    predicted_match_count: int
    predicted_round_count: int | None
    preconditions: list[_Precondition] = field(default_factory=list)

    @property
    def can_generate(self) -> bool:
        if self.active_entry_count == 0:
            return False
        return all(p.status != _FAIL for p in self.preconditions)


_GENERATOR_NAMES = {
    STAGE_TYPE_ROUND_ROBIN: "generate_round_robin",
    STAGE_TYPE_SWISS: "generate_swiss_round",
    STAGE_TYPE_SINGLE_ELIM: "generate_single_elim",
}


def _active_group_sizes(stage) -> Counter:
    """Return {group_key -> active_count} for active StageEntry rows
    only. Groups whose entries are ALL withdrawn are absent from this
    Counter — see ``_declared_group_keys`` for the declared set.

    Ungrouped entries use ``None`` as key — same convention as the
    round-robin generator.
    """
    return Counter(
        stage.entries.filter(status=StageEntry.Status.ACTIVE).values_list("group", flat=True)
    )


def _declared_group_keys(stage) -> list:
    """Return the distinct ``group`` keys across all entries on
    ``stage`` (regardless of status).

    The RR generator's ``_active_entries_by_group`` keys its buckets
    by declared groups — a group that exists but has only withdrawn
    entries will still be flagged as an empty bucket by the generator's
    guard. The UI planner must enumerate the same set so a zero-active
    declared group surfaces as a visible precondition failure instead
    of a generic POST error.
    """
    return list(stage.entries.values_list("group", flat=True).distinct().order_by("group"))


def _existing_match_count(stage) -> int:
    return Match.objects.filter(stage=stage).count()


def _display_stage_type(stage) -> str:
    """Human-readable label for ``stage.stage_type`` — used in the
    summary card + defensive fallback plan.

    ``core.models.Stage.stage_type`` has no ``choices=`` attribute,
    so ``get_stage_type_display()`` is unavailable. Normalise in one
    place instead of inlining ``.replace(...).title()`` at every call
    site.
    """
    return stage.stage_type.replace("_", " ").title()


def _se_round_bucket(label: str) -> str:
    """Bucket a single-elim match label into its round kind: ``F``,
    ``3RD``, ``QF``, ``SF``, or ``R{N}`` (R16/R32/etc. bucket
    per-size). Any future single-match label buckets as itself.

    Shared by :func:`_count_rounds_from_se_specs` (predicted counts
    from planner specs) and ``core.league_views._summarise_one``
    (observed counts from generated Match codes) so the predicted
    count and the post-generation count stay aligned.
    """
    if label.startswith("QF"):
        return "QF"
    if label.startswith("SF"):
        return "SF"
    if label.startswith("R") and ":" in label:
        return label.split(":", 1)[0]
    return label


def _count_rounds_from_se_specs(specs) -> int:
    """Count distinct SE rounds from a ``predict_single_elim_specs``
    result, bucketing labels via :func:`_se_round_bucket`."""
    return len({_se_round_bucket(spec.label) for spec in specs})


def _build_plan_rr(stage) -> _FixtureGenPlan:
    config = getattr(stage, "soccer_config", None)
    group_sizes = _active_group_sizes(stage)
    active = sum(group_sizes.values())
    existing_matches = _existing_match_count(stage)

    preconditions: list[_Precondition] = []

    if config is None or config.rr_legs is None:
        preconditions.append(
            _Precondition(
                "Round-robin format",
                _FAIL,
                "Set how many times each pair should play — edit the stage to "
                "choose single (1) or double (2) round-robin.",
            )
        )
        rr_legs = None
    elif config.rr_legs not in SUPPORTED_RR_LEGS:
        preconditions.append(
            _Precondition(
                "Round-robin format",
                _FAIL,
                f"Stage has {config.rr_legs} legs per pair, but only single (1) "
                f"and double (2) round-robin are supported.",
            )
        )
        rr_legs = None
    else:
        rr_legs = config.rr_legs
        detail = (
            "Single round-robin (each pair plays once)."
            if rr_legs == 1
            else "Double round-robin (each pair plays twice — home and away)."
        )
        preconditions.append(_Precondition("Round-robin format", _OK, detail))

    declared_groups = _declared_group_keys(stage)
    if not declared_groups:
        preconditions.append(
            _Precondition(
                "At least one active entry",
                _FAIL,
                "Add teams to this stage first.",
            )
        )
    else:
        for group_key in sorted(declared_groups, key=group_sort_key):
            n = group_sizes.get(group_key, 0)
            label = f"Group {group_key}" if group_key is not None else "Ungrouped"
            if n == 0:
                preconditions.append(
                    _Precondition(
                        label,
                        _FAIL,
                        "No active entries in this group (all withdrawn).",
                    )
                )
            elif n == 1:
                preconditions.append(
                    _Precondition(
                        label,
                        _WARN,
                        "Only 1 entry; 0 matches will be generated for this group.",
                    )
                )
            else:
                preconditions.append(
                    _Precondition(
                        label,
                        _OK,
                        f"{n} entries",
                    )
                )

    if existing_matches > 0:
        preconditions.append(
            _Precondition(
                "No existing matches",
                _FAIL,
                f"{existing_matches} match(es) already exist; unfreeze to regenerate.",
            )
        )
    else:
        preconditions.append(
            _Precondition(
                "No existing matches",
                _OK,
                "",
            )
        )

    # Predicted match count.
    if rr_legs is None:
        predicted_matches = 0
    else:
        predicted_matches = sum(rr_legs * n * (n - 1) // 2 for n in group_sizes.values() if n >= 2)

    # Predicted round count — only when every group has the same size
    # (uneven groups make the "rounds" concept ill-defined). Berger
    # tables for odd n pad to n+1 seats, yielding n rounds; even n
    # yields n-1 rounds. Formula must match the actual generator, not
    # the naive "n-1" closed form.
    if rr_legs and group_sizes and len(set(group_sizes.values())) == 1:
        max_n = next(iter(group_sizes.values()))
        if max_n < 2:
            predicted_rounds: int | None = 0
        else:
            rounds_per_leg = max_n if max_n % 2 else max_n - 1
            predicted_rounds = rr_legs * rounds_per_leg
    else:
        predicted_rounds = None

    return _FixtureGenPlan(
        stage_type_display=_display_stage_type(stage),
        generator_name=_GENERATOR_NAMES[STAGE_TYPE_ROUND_ROBIN],
        active_entry_count=active,
        predicted_match_count=predicted_matches,
        predicted_round_count=predicted_rounds,
        preconditions=preconditions,
    )


def _build_plan_swiss(stage) -> _FixtureGenPlan:
    config = getattr(stage, "soccer_config", None)
    active = stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
    existing_matches = _existing_match_count(stage)

    preconditions: list[_Precondition] = []

    if config is None or config.swiss_rounds is None:
        preconditions.append(
            _Precondition(
                "Number of Swiss rounds",
                _FAIL,
                "Set how many Swiss rounds the stage should run — "
                "edit the stage to choose a number.",
            )
        )
        swiss_rounds = None
    else:
        swiss_rounds = config.swiss_rounds
        preconditions.append(
            _Precondition(
                "Number of Swiss rounds",
                _OK,
                f"{swiss_rounds} rounds planned; this action generates round 1.",
            )
        )

    if active < 2:
        preconditions.append(
            _Precondition(
                "At least 2 active entries",
                _FAIL,
                "Swiss needs 2+ active teams.",
            )
        )
    else:
        preconditions.append(
            _Precondition(
                "At least 2 active entries",
                _OK,
                f"{active} entries",
            )
        )
        if active % 2 == 1:
            preconditions.append(
                _Precondition(
                    "Odd team count",
                    _WARN,
                    "One auto-bye will be created and auto-completed for this round.",
                )
            )

    if existing_matches > 0:
        preconditions.append(
            _Precondition(
                "No existing matches",
                _FAIL,
                f"{existing_matches} match(es) exist; round-2+ generation "
                f"uses a separate action. Unfreeze to regenerate from round 1.",
            )
        )
    else:
        preconditions.append(
            _Precondition(
                "No existing matches",
                _OK,
                "",
            )
        )

    predicted_matches = (active + 1) // 2 if active >= 2 else 0
    predicted_rounds = 1 if (active >= 2 and swiss_rounds) else None

    return _FixtureGenPlan(
        stage_type_display=_display_stage_type(stage),
        generator_name=_GENERATOR_NAMES[STAGE_TYPE_SWISS],
        active_entry_count=active,
        predicted_match_count=predicted_matches,
        predicted_round_count=predicted_rounds,
        preconditions=preconditions,
    )


def _build_plan_se(stage) -> _FixtureGenPlan:
    config = getattr(stage, "soccer_config", None)
    active = stage.entries.filter(status=StageEntry.Status.ACTIVE).count()
    existing_matches = _existing_match_count(stage)

    preconditions: list[_Precondition] = []

    if config is None or config.se_bracket_size is None:
        preconditions.append(
            _Precondition(
                "Bracket size",
                _FAIL,
                "Set the bracket size on the stage — 2, 4, 8, 16, 32, 64, 128, or 256 teams.",
            )
        )
        bracket_size = None
    elif config.se_bracket_size not in SUPPORTED_SE_BRACKET_SIZES:
        preconditions.append(
            _Precondition(
                "Bracket size",
                _FAIL,
                f"Bracket size {config.se_bracket_size} isn't supported. "
                f"Pick one of {', '.join(str(n) for n in sorted(SUPPORTED_SE_BRACKET_SIZES))}.",
            )
        )
        bracket_size = None
    else:
        bracket_size = config.se_bracket_size
        preconditions.append(
            _Precondition("Bracket size", _OK, f"{bracket_size}-team single-elimination bracket")
        )

    if bracket_size is None:
        # The missing-bracket-size fail row above already tells the host
        # what to fix; skip emitting a derived "set bracket size first"
        # row to keep the preconditions table one-root-cause-one-row.
        team_range_ok = False
    elif active == 0:
        team_range_ok = False
        preconditions.append(
            _Precondition(
                "Active entries within bracket",
                _FAIL,
                "No active entries; add teams first.",
            )
        )
    elif active == 1:
        team_range_ok = False
        preconditions.append(
            _Precondition(
                "Active entries within bracket",
                _FAIL,
                "Single-elim needs at least 2 teams.",
            )
        )
    elif active > bracket_size:
        team_range_ok = False
        preconditions.append(
            _Precondition(
                "Active entries within bracket",
                _FAIL,
                f"{active} teams exceed bracket size {bracket_size}; "
                f"widen the bracket or withdraw teams.",
            )
        )
    else:
        team_range_ok = True
        preconditions.append(
            _Precondition(
                "Active entries within bracket",
                _OK,
                f"{active} / {bracket_size}",
            )
        )

    if existing_matches > 0:
        preconditions.append(
            _Precondition(
                "No existing matches",
                _FAIL,
                f"{existing_matches} match(es) already exist; unfreeze to regenerate.",
            )
        )
    else:
        preconditions.append(
            _Precondition(
                "No existing matches",
                _OK,
                "",
            )
        )

    # Predicted match count: simulate the pure bracket planner. Round
    # count is derived from the emitted specs (not from log2(bracket_size))
    # so undersized brackets — where early rounds collapse via byes —
    # get the correct count.
    predicted_matches = 0
    predicted_rounds: int | None = None
    if bracket_size is not None and team_range_ok:
        has_bronze = stage.league.tournament.has_third_place_match
        specs = predict_single_elim_specs(
            t=active, bracket_size=bracket_size, has_bronze=has_bronze
        )
        predicted_matches = len(specs)
        predicted_rounds = _count_rounds_from_se_specs(specs)

    return _FixtureGenPlan(
        stage_type_display=_display_stage_type(stage),
        generator_name=_GENERATOR_NAMES[STAGE_TYPE_SINGLE_ELIM],
        active_entry_count=active,
        predicted_match_count=predicted_matches,
        predicted_round_count=predicted_rounds,
        preconditions=preconditions,
    )


def _build_plan(stage) -> _FixtureGenPlan:
    """Compute the view-model. Pure read; no DB writes.

    Dispatches by stage_type to type-specific builders; each handles
    preconditions and predicted counts.
    """
    if stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        return _build_plan_rr(stage)
    if stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        return _build_plan_se(stage)
    if stage.stage_type == STAGE_TYPE_SWISS:
        return _build_plan_swiss(stage)
    # Defensive: unknown stage type (e.g. a rogue DB update). Fail
    # with a visible precondition rather than a 500.
    display = _display_stage_type(stage) or stage.stage_type
    return _FixtureGenPlan(
        stage_type_display=display,
        generator_name="",
        active_entry_count=0,
        predicted_match_count=0,
        predicted_round_count=None,
        preconditions=[
            _Precondition(
                "Supported stage type",
                _FAIL,
                f"stage_type={stage.stage_type!r} is not recognised.",
            )
        ],
    )


def _summarise(result) -> int:
    """Return the match count produced by a generator result.

    ``list[Match]`` → ``len(result)``. ``StageRound`` → prefer the
    ``GENERATED_MATCH_COUNT_ATTR`` attribute the Swiss generator
    stashes inside its transaction; fall back to a live query for
    test callers that hand-craft a ``StageRound`` without going
    through the generator.

    The stashed count is race-free because it's captured before the
    generator commits, so a concurrent unfreeze that lands between
    commit and flash-build can't lap us. The fallback path is
    documented but should not be hit by the production generator.
    """
    if isinstance(result, StageRound):
        stashed = getattr(result, GENERATED_MATCH_COUNT_ATTR, None)
        if stashed is not None:
            return stashed
        return result.matches.count()
    return len(result)


def _autoplace_confirm_url(stage) -> str:
    """URL of the auto-place confirm page for ``stage``.

    Pure URL builder shared by the generate-fixtures / Swiss
    next-round success flashes (via :func:`_flash_generated`) and the
    auto-place confirm view's self-referencing ``next`` links.
    """
    league = stage.league
    return reverse(
        "tournament:stage_autoplace_confirm",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def _flash_generated(request, stage, *, summary: str, link_label: str) -> None:
    """Success flash for a fixture-generation POST: ``summary`` plus
    a link to the auto-place confirm page.

    The two call sites (generate fixtures, Swiss next round) share
    the flash shape but not the wording, so both strings stay at the
    call sites.
    """
    url = _autoplace_confirm_url(stage)
    messages.success(
        request,
        mark_safe(f'{summary} <a href="{escape(url)}">{link_label}</a>'),
    )


class StageGenerateFixturesView(HostRequiredMixin, _StageScopedMixin, _ConfirmPageMixin, View):
    """GET renders the confirm plan; POST runs the generator.

    Host-only (``HostRequiredMixin``). Editors 403, viewers/anon 404
    via visibility-first mixin. PUT/PATCH/DELETE/TRACE are stripped
    so a CSRF'd PUT can't bypass later precondition checks — mirrors
    the shape of other mutating stage views.
    """

    template_name = "stage/generate_fixtures_confirm.html"
    http_method_names = ["get", "post", "head", "options"]

    def _extra_context(self, stage):
        return {"plan": _build_plan(stage)}

    def post(self, request, *args, **kwargs):
        stage = self.get_stage()
        try:
            result = generate_fixtures(stage, actor=request.user)
        except FixtureGenerationError as exc:
            ctx = self._context()
            ctx["error_message"] = first_message_of(exc)
            return render(request, self.template_name, ctx)
        match_count = _summarise(result)
        _flash_generated(
            request,
            stage,
            summary=f"Generated {match_count} match{pluralize(match_count, 'es')}.",
            link_label="Auto-place the schedule.",
        )
        return redirect(_list_url(self))
