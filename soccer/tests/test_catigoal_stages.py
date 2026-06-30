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
    # A whole Swiss phase published as a single stage (RCJI26), no round number.
    assert classify_stage("Swiss") == (SWISS, None)
    assert classify_stage("swiss") == (SWISS, None)
    assert classify_stage("Swiss System") == (SWISS, None)
    assert classify_stage("Swiss Stage") == (SWISS, None)
    assert classify_stage("2vs2LW Groupphase 5") == (ROUND_ROBIN, 5)
    assert classify_stage("Round Robin") == (ROUND_ROBIN, None)
    assert classify_stage("Group Phase") == (ROUND_ROBIN, None)
    assert classify_stage("RR") == (ROUND_ROBIN, None)
    assert classify_stage("Stage 1") == (ROUND_ROBIN, None)
    assert classify_stage("Semifinals") == (SINGLE_ELIM, None)
    assert classify_stage("Finals") == (SINGLE_ELIM, None)
    assert classify_stage("Final") == (SINGLE_ELIM, None)
    # Broader knockout vocabulary
    assert classify_stage("Quarterfinals") == (SINGLE_ELIM, None)
    assert classify_stage("Quarters") == (SINGLE_ELIM, None)
    assert classify_stage("Playoffs") == (SINGLE_ELIM, None)
    assert classify_stage("Play-off") == (SINGLE_ELIM, None)
    assert classify_stage("Knockout") == (SINGLE_ELIM, None)
    assert classify_stage("Round of 16") == (SINGLE_ELIM, None)
    assert classify_stage("Last 8") == (SINGLE_ELIM, None)
    assert classify_stage("Third place") == (SINGLE_ELIM, None)
    assert classify_stage("Bronze Match") == (SINGLE_ELIM, None)
    # Abbreviations only when they form the whole name (with optional leg no.)
    assert classify_stage("QF") == (SINGLE_ELIM, None)
    assert classify_stage("SF2") == (SINGLE_ELIM, None)
    assert classify_stage("RO16") == (SINGLE_ELIM, None)
    # Broader round-robin / group vocabulary
    assert classify_stage("Pool A") == (ROUND_ROBIN, None)
    assert classify_stage("Preliminary") == (ROUND_ROBIN, None)
    assert classify_stage("Division 2") == (ROUND_ROBIN, None)
    assert classify_stage("Interview 3") == (SKIP, None)
    assert classify_stage("Friendly Match") == (SKIP, None)
    # "bracket" stays deliberately unclassified (too generic), and a bare
    # abbreviation embedded in a word must not trigger a false knockout match.
    assert classify_stage("Mystery Bracket") == (UNKNOWN, None)
    assert classify_stage("Transfer Window") == (UNKNOWN, None)


def test_group_name_to_int():
    assert group_name_to_int("Group 2") == 2
    assert group_name_to_int(" 1. Set") is None  # finals leg, not a group
    assert group_name_to_int(None) is None


def test_finals_leg():
    assert finals_leg(" 1. Set") == 1
    assert finals_leg(" 2. Set") == 2
    assert finals_leg("Group 1") is None
    assert finals_leg(None) is None
