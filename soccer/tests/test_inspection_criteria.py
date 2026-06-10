from soccer.inspection_criteria import BOOL, NUMBER, Criterion


def test_number_criterion_passes_at_or_below_limit():
    c = Criterion("diameter_cm", "Diameter", NUMBER, "cm", limit=18.0)
    assert c.evaluate(value_number=18.0) is True
    assert c.evaluate(value_number=17.5) is True
    assert c.evaluate(value_number=18.1) is False


def test_number_criterion_none_value_is_unknown():
    c = Criterion("diameter_cm", "Diameter", NUMBER, "cm", limit=18.0)
    assert c.evaluate(value_number=None) is None


def test_bool_criterion_matches_expected():
    c = Criterion("top_marker", "Top marker", BOOL)
    assert c.evaluate(value_bool=True) is True
    assert c.evaluate(value_bool=False) is False
    assert c.evaluate(value_bool=None) is None


def test_number_criterion_no_limit_always_passes_when_present():
    c = Criterion("weight_g", "Weight", NUMBER, "g", limit=None)
    assert c.evaluate(value_number=9999) is True
