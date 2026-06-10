from soccer.inspection_criteria import BOOL, NUMBER, Criterion, template_for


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


def test_vision_template_has_no_weight_and_18cm_diameter():
    crits = {c.key: c for c in template_for("vision")}
    assert "weight_g" not in crits
    assert crits["diameter_cm"].limit == 18.0
    assert crits["ball_zone_cm"].limit == 1.5
    # Shared checks present
    assert "voltage_v" in crits and "top_marker" in crits


def test_infrared_template_has_weight_and_22cm_and_ir_check():
    crits = {c.key: c for c in template_for("infrared")}
    assert crits["weight_g"].limit == 1500.0
    assert crits["diameter_cm"].limit == 22.0
    assert "no_ir_emission" in crits


def test_unknown_category_raises():
    import pytest

    with pytest.raises(KeyError):
        template_for("entry")
