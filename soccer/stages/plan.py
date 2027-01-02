"""Create a league's whole stage plan: its stages, their soccer config and the links between them.

The one place the format suggestions (#341) and the setup wizard (#310) make stages, so a plan
made by either is edited the same way on the stage pages afterwards.

Only the stages and their configs are made here. Planned knockout slots (the pending matches
of #378 B5c) are created by the same call once that work is on this branch: it is the single
place to call ``plan_single_elim`` from, so the wizard and the suggestions get it together.
"""

from dataclasses import dataclass
from itertools import pairwise

from django.core.exceptions import ValidationError
from django.utils.translation import gettext as _

from core.models import Stage
from soccer.models import (
    KNOCKOUT_BRACKET,
    KNOCKOUT_FINAL_THIRD,
    KNOCKOUT_PAGE_PLAYOFF,
    KNOCKOUT_SINGLE_ROUND,
    SOCCER_LEAGUE_APP,
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SUPPORTED_SE_BRACKET_SIZES,
    SoccerStageConfig,
)


@dataclass(frozen=True)
class StageSpec:
    name: str
    stage_type: str
    rr_legs: int | None = None
    swiss_rounds: int | None = None
    se_bracket_size: int | None = None
    knockout_format: str = KNOCKOUT_BRACKET
    third_place_match: bool = True
    num_qualifiers: int | None = None  # how many of this stage's entries advance


def knockout_spec(name: str, knockout_format: str | None, size: int) -> StageSpec:
    """A knockout stage taking ``size`` teams in ``knockout_format`` (None: a plain bracket).

    A page playoff of 3 has no third-place match (the 2nd and 3rd play for the final); of 4 it
    has one.
    """
    fmt = knockout_format or KNOCKOUT_BRACKET
    return StageSpec(
        name,
        STAGE_TYPE_SINGLE_ELIM,
        se_bracket_size=size,
        knockout_format=fmt,
        third_place_match=not (
            fmt == KNOCKOUT_SINGLE_ROUND or (fmt == KNOCKOUT_PAGE_PLAYOFF and size == 3)
        ),
    )


def check_plan(specs) -> None:
    """Refuse a plan whose stages do not fit together; raises ``ValidationError``.

    A stage's ``num_qualifiers`` must fill the knockout that follows it exactly.
    """
    for spec in specs:
        if spec.stage_type == STAGE_TYPE_SINGLE_ELIM:
            ok = {
                KNOCKOUT_BRACKET: spec.se_bracket_size in SUPPORTED_SE_BRACKET_SIZES,
                KNOCKOUT_PAGE_PLAYOFF: spec.se_bracket_size in (3, 4),
                KNOCKOUT_FINAL_THIRD: spec.se_bracket_size == 4,
                KNOCKOUT_SINGLE_ROUND: bool(
                    spec.se_bracket_size
                    and spec.se_bracket_size >= 2
                    and spec.se_bracket_size % 2 == 0
                ),
            }.get(getattr(spec, "knockout_format", KNOCKOUT_BRACKET), False)
            if not ok:
                raise ValidationError(
                    _("%(stage)s: %(size)s is not a valid size.")
                    % {"stage": spec.name, "size": spec.se_bracket_size}
                )
    for previous, nxt in pairwise(specs):
        feeds_knockout = nxt.stage_type == STAGE_TYPE_SINGLE_ELIM
        if feeds_knockout and previous.num_qualifiers not in (None, nxt.se_bracket_size):
            raise ValidationError(
                _("%(source)s sends %(count)s to %(target)s, which takes %(size)s.")
                % {
                    "source": previous.name,
                    "count": previous.num_qualifiers,
                    "target": nxt.name,
                    "size": nxt.se_bracket_size,
                }
            )


def create_stage_plan(league, specs) -> list[Stage]:
    """Stages ``1..N`` with their configs; each later stage is seeded from the one before.

    Rows are saved one at a time (each reaches the audit log). The caller holds the tournament
    lock inside its transaction and has checked the league has no stages yet.
    """
    specs = list(specs)
    check_plan(specs)
    stages = []
    for order, spec in enumerate(specs, start=1):
        stage = Stage.objects.create(
            league=league,
            name=spec.name,
            order=order,
            league_app=SOCCER_LEAGUE_APP,
            stage_type=spec.stage_type,
        )
        SoccerStageConfig.objects.create(
            stage=stage,
            rr_legs=spec.rr_legs,
            swiss_rounds=spec.swiss_rounds,
            se_bracket_size=spec.se_bracket_size,
            knockout_format=getattr(spec, "knockout_format", KNOCKOUT_BRACKET),
            third_place_match=getattr(spec, "third_place_match", True),
            takes_from_place=1,
            takes_to_place=(specs[order - 2].num_qualifiers if order > 1 else None),
            seed_source_stage=stages[-1] if stages else None,
        )
        stages.append(stage)
    return stages


def specs_from_template(plan, *, swiss_rounds: int) -> list[StageSpec]:
    """The template's stage plan as specs. ``swiss_rounds`` fills a Swiss stage marked ``auto``.

    A stage's ``qualifiers`` in the template is how many teams the *knockout it feeds* takes;
    here it is put on the stage before it as ``num_qualifiers``, and the knockout's size.
    """
    specs: list[StageSpec] = []
    for item in plan:
        if item.type == STAGE_TYPE_SWISS:
            rounds = swiss_rounds if item.rounds in (None, "auto") else item.rounds
            specs.append(StageSpec(item.name, STAGE_TYPE_SWISS, swiss_rounds=rounds))
        elif item.type == STAGE_TYPE_ROUND_ROBIN:
            specs.append(StageSpec(item.name, STAGE_TYPE_ROUND_ROBIN, rr_legs=1))
        else:
            size = item.qualifiers or 4
            specs.append(knockout_spec(item.name, item.format, size))
            if specs[:-1]:
                previous = specs[-2]
                specs[-2] = StageSpec(**{**previous.__dict__, "num_qualifiers": size})
    return specs
