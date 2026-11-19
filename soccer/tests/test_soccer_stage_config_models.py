"""soccer.SoccerStageConfig validation."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError

from core.models import StageEntry
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TournamentFactory,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    SoccerStageConfig,
)
from soccer.tests.factories import SoccerStageConfigFactory

RR, SWISS, SE = STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SWISS, STAGE_TYPE_SINGLE_ELIM


def _errors(stage, *, entries=0, **fields):
    for _ in range(entries):
        StageEntryFactory(stage=stage)
    try:
        SoccerStageConfig(stage=stage, **fields).full_clean()
    except ValidationError as exc:
        return exc.message_dict
    return {}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("stage_type", "fields", "entries"),
    [
        (SE, {"se_bracket_size": 2}, 0),
        (
            SE,
            {"se_bracket_size": 3, "knockout_format": "page_playoff", "third_place_match": False},
            0,
        ),
        (
            SE,
            {"se_bracket_size": 4, "knockout_format": "page_playoff", "third_place_match": True},
            0,
        ),
        (
            SE,
            {"se_bracket_size": 4, "knockout_format": "final_third", "third_place_match": True},
            0,
        ),
        (SWISS, {"swiss_rounds": 1}, 2),  # max_rounds_for boundaries
        (SWISS, {"swiss_rounds": 3}, 4),
        (SWISS, {"swiss_rounds": 5}, 5),
    ],
)
def test_clean_accepts(stage_type, fields, entries):
    assert _errors(StageFactory(stage_type=stage_type), entries=entries, **fields) == {}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("stage_type", "fields", "entries", "error_fields"),
    [
        (RR, {}, 0, {"rr_legs"}),
        (RR, {"rr_legs": 1, "swiss_rounds": 3}, 0, {"swiss_rounds"}),
        (SWISS, {"swiss_rounds": 3, "se_bracket_size": 4}, 4, {"se_bracket_size"}),
        (SE, {"rr_legs": 1}, 0, {"rr_legs", "se_bracket_size"}),
        ("drivetrain", {"rr_legs": 1}, 0, {"__all__"}),
        (RR, {"rr_legs": 3}, 0, {"rr_legs"}),
        *[(SE, {"se_bracket_size": size}, 0, {"se_bracket_size"}) for size in (0, 1, 3, 6, 12)],
        # A bracket never takes 3; the other formats have their own sizes.
        (SE, {"se_bracket_size": 8, "knockout_format": "page_playoff"}, 0, {"se_bracket_size"}),
        (SE, {"se_bracket_size": 2, "knockout_format": "page_playoff"}, 0, {"se_bracket_size"}),
        # The size has to agree with the third-place match.
        (
            SE,
            {"se_bracket_size": 3, "knockout_format": "page_playoff", "third_place_match": True},
            0,
            {"se_bracket_size"},
        ),
        (
            SE,
            {"se_bracket_size": 4, "knockout_format": "page_playoff", "third_place_match": False},
            0,
            {"se_bracket_size"},
        ),
        (SE, {"se_bracket_size": 8, "knockout_format": "final_third"}, 0, {"se_bracket_size"}),
        (
            SE,
            {"se_bracket_size": 4, "knockout_format": "final_third", "third_place_match": False},
            0,
            {"third_place_match"},
        ),
        (RR, {"rr_legs": 1, "knockout_format": "page_playoff"}, 0, {"knockout_format"}),
        (SWISS, {"swiss_rounds": 0}, 4, {"swiss_rounds"}),
        (SWISS, {"swiss_rounds": 3}, 0, {"swiss_rounds"}),
        (SWISS, {"swiss_rounds": 3}, 1, {"swiss_rounds"}),
        (SWISS, {"swiss_rounds": 2}, 2, {"swiss_rounds"}),  # over max_rounds_for
        (SWISS, {"swiss_rounds": 4}, 4, {"swiss_rounds"}),
        (SWISS, {"swiss_rounds": 6}, 5, {"swiss_rounds"}),
    ],
)
def test_clean_rejects(stage_type, fields, entries, error_fields):
    errors = _errors(StageFactory(stage_type=stage_type), entries=entries, **fields)
    assert error_fields <= set(errors)


@pytest.mark.django_db
def test_swiss_feasibility_counts_only_active_entries():
    stage = StageFactory(stage_type=SWISS)
    StageEntryFactory(stage=stage, status=StageEntry.Status.WITHDRAWN)
    assert "swiss_rounds" in _errors(stage, entries=4, swiss_rounds=4)


def _seed_source(kind, target):
    league = target.league
    match kind:
        case "itself":
            return target
        case "other_tournament":
            return StageFactory(league=LeagueFactory(tournament=TournamentFactory()), stage_type=RR)
        case "sibling_league":
            return StageFactory(league=LeagueFactory(tournament=league.tournament), stage_type=RR)
        case "later_stage":
            return StageFactory(league=league, order=5, stage_type=RR)
        case "non_soccer":
            return StageFactory(league=league, order=1, league_app="rescue", stage_type=RR)


@pytest.mark.django_db
@pytest.mark.parametrize("kind", ["itself", "sibling_league", "later_stage", "non_soccer"])
def test_clean_rejects_bad_seed_sources(kind):
    target = StageFactory(order=2, stage_type=SE)
    errors = _errors(target, se_bracket_size=4, seed_source_stage=_seed_source(kind, target))
    assert "seed_source_stage" in errors
    if kind == "sibling_league":
        assert "same league" in errors["seed_source_stage"][0]


@pytest.mark.django_db
def test_clean_accepts_an_earlier_stage_of_the_same_league_as_seed_source():
    league = LeagueFactory()
    source = StageFactory(league=league, order=1, stage_type=RR)
    target = StageFactory(league=league, order=2, stage_type=SE)
    assert _errors(target, se_bracket_size=4, seed_source_stage=source) == {}


@pytest.mark.parametrize("n, valid", [(None, True), (0, True), (4, True), (5, True), (6, False)])
@pytest.mark.django_db
def test_stage_referees_per_match_cap_is_five(n, valid):
    stage = StageFactory(stage_type=RR)
    config = SoccerStageConfigFactory(stage=stage)
    config.referees_per_match = n
    if valid:
        config.full_clean()
        config.save()
        return
    with pytest.raises(ValidationError):
        config.full_clean()
    with pytest.raises(IntegrityError):
        SoccerStageConfig.objects.filter(pk=config.pk).update(referees_per_match=n)
