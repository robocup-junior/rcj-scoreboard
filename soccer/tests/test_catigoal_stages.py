from soccer.catigoal.stages import (
    ROUND_ROBIN,
    SINGLE_ELIM,
    SKIP,
    SWISS,
    UNKNOWN,
    classify_stage,
    finals_leg,
    group_name_to_int,
)


def test_classify_stage():
    assert classify_stage("SwissR3") == (SWISS, 3)
    assert classify_stage("Swiss R7") == (SWISS, 7)
    assert classify_stage("2vs2LW Groupphase 5") == (ROUND_ROBIN, 5)
    assert classify_stage("Round Robin") == (ROUND_ROBIN, None)
    assert classify_stage("Group Phase") == (ROUND_ROBIN, None)
    assert classify_stage("RR") == (ROUND_ROBIN, None)
    assert classify_stage("Stage 1") == (ROUND_ROBIN, None)
    assert classify_stage("Semifinals") == (SINGLE_ELIM, None)
    assert classify_stage("Finals") == (SINGLE_ELIM, None)
    assert classify_stage("Final") == (SINGLE_ELIM, None)
    assert classify_stage("Interview 3") == (SKIP, None)
    assert classify_stage("Friendly Match") == (SKIP, None)
    assert classify_stage("Mystery Bracket") == (UNKNOWN, None)


def test_group_name_to_int():
    assert group_name_to_int("Group 2") == 2
    assert group_name_to_int(" 1. Set") is None  # finals leg, not a group
    assert group_name_to_int(None) is None


def test_finals_leg():
    assert finals_leg(" 1. Set") == 1
    assert finals_leg(" 2. Set") == 2
    assert finals_leg("Group 1") is None
    assert finals_leg(None) is None
