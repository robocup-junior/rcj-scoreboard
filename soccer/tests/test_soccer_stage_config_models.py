"""soccer.SoccerStageConfig validation, DB constraints and deletion semantics."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.db.models.deletion import RestrictedError

from core.models import Stage, StageEntry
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
    max_rounds_for,
)
from soccer.tests.factories import SoccerStageConfigFactory

RR, SWISS, SE = STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SWISS, STAGE_TYPE_SINGLE_ELIM


@pytest.mark.parametrize(("n", "expected"), [(2, 1)])
def test_max_rounds_for(n, expected):
    assert max_rounds_for(n) == expected


@pytest.mark.parametrize("n", [1])
def test_max_rounds_for_rejects_fewer_than_two_teams(n):
    with pytest.raises(ValueError):
        max_rounds_for(n)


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
        (RR, {"rr_legs": 0}, 0, {"rr_legs"}),
        (RR, {"rr_legs": 11}, 0, {"rr_legs"}),
        *[(SE, {"se_bracket_size": size}, 0, {"se_bracket_size"}) for size in (0, 3, 12)],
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
def test_clean_rejects_non_soccer_league_app():
    errors = _errors(StageFactory(league_app="rescue", stage_type=RR), rr_legs=1)
    assert "league_app" in errors["__all__"][0]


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


@pytest.mark.django_db
def test_one_config_per_stage():
    stage = StageFactory(stage_type=RR)
    SoccerStageConfigFactory(stage=stage)
    with pytest.raises(IntegrityError):
        SoccerStageConfigFactory(stage=stage)


@pytest.mark.django_db
def test_seed_source_is_restricted_but_a_tournament_delete_sweeps_everything():
    """RESTRICT (not PROTECT) so a tournament-wide cascade can remove both stages."""
    league = LeagueFactory()
    source = StageFactory(league=league, order=1, stage_type=RR)
    target = StageFactory(league=league, order=2, stage_type=SE)
    config = SoccerStageConfigFactory(stage=target, seed_source_stage=source)
    assert list(source.seeds_for.all()) == [config]
    with pytest.raises(RestrictedError):
        source.delete()
    source.league.tournament.delete()
    assert not Stage.objects.exists()
    assert not SoccerStageConfig.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("stage_type", "fields"),
    [
        (RR, {}),
        (RR, {"rr_legs": 1, "swiss_rounds": 3}),
        (RR, {"rr_legs": 1, "se_bracket_size": 4}),
        (RR, {"swiss_rounds": 3, "se_bracket_size": 4}),
        (RR, {"rr_legs": 1, "swiss_rounds": 3, "se_bracket_size": 4}),
        (RR, {"rr_legs": 0}),
        (SWISS, {"swiss_rounds": 0}),
        *[(SE, {"se_bracket_size": size}) for size in (1, 3, 255, 512)],
        (SE, {"se_bracket_size": 8, "knockout_format": "page_playoff"}),
        (SE, {"se_bracket_size": 2, "knockout_format": "page_playoff"}),
        (SE, {"se_bracket_size": 3, "knockout_format": "final_third"}),
        (SE, {"se_bracket_size": 4, "knockout_format": "wat"}),
        (RR, {"rr_legs": 1, "knockout_format": "page_playoff"}),
        (RR, {"rr_legs": 1, "takes_to_place": 0}),
        (RR, {"rr_legs": 1, "takes_from_place": 0}),
        (RR, {"rr_legs": 1, "takes_from_place": 5, "takes_to_place": 4}),
    ],
)
def test_db_check_constraints_backstop_clean(stage_type, fields):
    with pytest.raises(IntegrityError):
        SoccerStageConfig.objects.create(stage=StageFactory(stage_type=stage_type), **fields)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("knockout_format", "size"),
    [("bracket", 4), ("page_playoff", 3), ("page_playoff", 4), ("final_third", 4)],
)
def test_db_accepts_each_format_at_its_own_sizes(knockout_format, size):
    config = SoccerStageConfig.objects.create(
        stage=StageFactory(stage_type=SE), se_bracket_size=size, knockout_format=knockout_format
    )
    assert config.knockout_format == knockout_format


@pytest.mark.django_db
def test_stage_is_immutable_through_save_but_other_fields_are_editable():
    config = SoccerStageConfigFactory()
    config.takes_to_place = 2
    config.save()
    config.refresh_from_db()
    assert config.takes_to_place == 2
    config.stage = StageFactory(stage_type=RR)
    with pytest.raises(ValueError):
        config.save()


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
