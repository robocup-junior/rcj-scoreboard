"""soccer.SoccerStageConfig validation, DB constraints and deletion semantics."""

import pytest
from django.core.exceptions import ValidationError

from core.models import StageEntry
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SoccerStageConfig,
    max_rounds_for,
)

RR, SWISS, SE = STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SWISS, STAGE_TYPE_SINGLE_ELIM


def test_max_rounds_for():
    assert max_rounds_for(2) == 1
    with pytest.raises(ValueError):
        max_rounds_for(1)


def _errors(stage, **fields):
    try:
        SoccerStageConfig(stage=stage, **fields).full_clean()
    except ValidationError as exc:
        return exc.message_dict
    return {}


def _seed_source(kind, target):
    league = target.league
    match kind:
        case "itself":
            return target
        case "sibling_league":
            return StageFactory(league=LeagueFactory(tournament=league.tournament), stage_type=RR)
        case "later_stage":
            return StageFactory(league=league, order=5, stage_type=RR)
        case "non_soccer":
            return StageFactory(league=league, order=1, league_app="rescue", stage_type=RR)


@pytest.mark.django_db
def test_clean_accepts_and_rejects_each_stage_type_config():
    """One stage per type, validated against every case (``full_clean`` writes nothing)."""
    se, rr = StageFactory(stage_type=SE), StageFactory(stage_type=RR)

    def check(stage, fields, error_fields=None):
        errors = _errors(stage, **fields)
        if error_fields is None:
            assert errors == {}, fields
        else:
            assert error_fields <= set(errors), (fields, errors)

    for fields in [
        {"se_bracket_size": 2},
        {"se_bracket_size": 3, "knockout_format": "page_playoff", "third_place_match": False},
        {"se_bracket_size": 4, "knockout_format": "page_playoff", "third_place_match": True},
        {"se_bracket_size": 4, "knockout_format": "final_third", "third_place_match": True},
    ]:
        check(se, fields)
    check(rr, {"rr_legs": 1, "swiss_rounds": 3}, {"swiss_rounds"})
    check(rr, {}, {"rr_legs"})
    check(rr, {"rr_legs": 0}, {"rr_legs"})
    check(rr, {"rr_legs": 11}, {"rr_legs"})
    check(rr, {"rr_legs": 1, "knockout_format": "page_playoff"}, {"knockout_format"})
    check(se, {"rr_legs": 1}, {"rr_legs", "se_bracket_size"})
    for size in (0, 3, 12):
        check(se, {"se_bracket_size": size}, {"se_bracket_size"})
    # A bracket never takes 3; the other formats have their own sizes.
    for size in (8, 2):
        check(se, {"se_bracket_size": size, "knockout_format": "page_playoff"}, {"se_bracket_size"})
    # The size has to agree with the third-place match.
    check(
        se,
        {"se_bracket_size": 3, "knockout_format": "page_playoff", "third_place_match": True},
        {"se_bracket_size"},
    )
    check(
        se,
        {"se_bracket_size": 4, "knockout_format": "page_playoff", "third_place_match": False},
        {"se_bracket_size"},
    )
    check(se, {"se_bracket_size": 8, "knockout_format": "final_third"}, {"se_bracket_size"})
    check(
        se,
        {"se_bracket_size": 4, "knockout_format": "final_third", "third_place_match": False},
        {"third_place_match"},
    )
    check(StageFactory(stage_type="drivetrain"), {"rr_legs": 1}, {"__all__"})
    errors = _errors(StageFactory(league_app="rescue", stage_type=RR), rr_legs=1)
    assert "league_app" in errors["__all__"][0]

    # Swiss rounds against the active entries (a withdrawn one does not count), entries added
    # as the cases ask for more.
    swiss = StageFactory(stage_type=SWISS)
    StageEntryFactory(stage=swiss, status=StageEntry.Status.WITHDRAWN)
    check(swiss, {"swiss_rounds": 3, "se_bracket_size": 4}, {"swiss_rounds", "se_bracket_size"})
    check(swiss, {"swiss_rounds": 3}, {"swiss_rounds"})  # no teams
    for active, accepted, rejected in [(1, None, 3), (2, 1, 2), (4, 3, 4), (5, 5, 6)]:
        for _ in range(active - swiss.entries.exclude(status="withdrawn").count()):
            StageEntryFactory(stage=swiss)
        if accepted:
            check(swiss, {"swiss_rounds": accepted})
        check(swiss, {"swiss_rounds": rejected}, {"swiss_rounds"})
    check(swiss, {"swiss_rounds": 0}, {"swiss_rounds"})

    # A seed source must be an earlier stage of the same soccer league.
    target = StageFactory(order=2, stage_type=SE)
    for kind in ("itself", "sibling_league", "later_stage", "non_soccer"):
        errors = _errors(target, se_bracket_size=4, seed_source_stage=_seed_source(kind, target))
        assert "seed_source_stage" in errors, kind
        if kind == "sibling_league":
            assert "same league" in errors["seed_source_stage"][0]
    league = LeagueFactory()
    source = StageFactory(league=league, order=1, stage_type=RR)
    later = StageFactory(league=league, order=2, stage_type=SE)
    assert _errors(later, se_bracket_size=4, seed_source_stage=source) == {}
