from soccer.inspection_criteria import BOOL, NUMBER, Criterion, template_for


def test_number_criterion_passes_at_or_below_limit():
    c = Criterion("sample_cm", "Sample length", NUMBER, "cm", limit=18.0)
    assert c.evaluate(value_number=18.0) is True
    assert c.evaluate(value_number=17.5) is True
    assert c.evaluate(value_number=18.1) is False


def test_number_criterion_none_value_is_unknown():
    c = Criterion("sample_cm", "Sample length", NUMBER, "cm", limit=18.0)
    assert c.evaluate(value_number=None) is None


def test_bool_criterion_matches_expected():
    c = Criterion("top_marker", "Top marker", BOOL)
    assert c.evaluate(value_bool=True) is True
    assert c.evaluate(value_bool=False) is False
    assert c.evaluate(value_bool=None) is None


def test_number_criterion_no_limit_always_passes_when_present():
    c = Criterion("weight_g", "Weight", NUMBER, "g", limit=None)
    assert c.evaluate(value_number=9999) is True


def test_vision_template_combines_dimensions_and_boolean_ball_zone():
    crits = {c.key: c for c in template_for("vision")}
    assert "weight_g" not in crits
    # #63: diameter + height collapse into one pass/fail with the 18cm
    # limit embedded in the label (no longer separate numeric fields).
    assert "diameter_cm" not in crits and "height_cm" not in crits
    assert crits["dimensions_ok"].kind == BOOL
    assert "18 cm" in crits["dimensions_ok"].label
    # #65: ball-capturing zone is a pass/fail, not a measurement.
    assert "ball_zone_cm" not in crits
    assert crits["ball_zone_ok"].kind == BOOL
    assert "1.5 cm" in crits["ball_zone_ok"].label
    # Shared checks present
    assert "voltage_v" in crits and "top_marker" in crits


def test_infrared_template_combines_dimensions_keeps_weight_and_ir_check():
    crits = {c.key: c for c in template_for("infrared")}
    assert crits["weight_g"].limit == 1500.0
    assert "diameter_cm" not in crits and "height_cm" not in crits
    assert crits["dimensions_ok"].kind == BOOL
    assert "22 cm" in crits["dimensions_ok"].label
    assert crits["ball_zone_ok"].kind == BOOL
    assert "no_ir_emission" in crits


def test_unknown_category_raises():
    import pytest

    with pytest.raises(KeyError):
        template_for("entry")
