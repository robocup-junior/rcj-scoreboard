import pytest

from soccer.inspection_forms import build_inspection_form_class

pytestmark = pytest.mark.django_db


def test_form_has_a_field_per_criterion_for_infrared():
    FormClass = build_inspection_form_class("infrared")
    form = FormClass()
    # Numeric + bool criterion fields are present, plus result + notes.
    assert "crit_dimensions_ok" in form.fields  # combined diameter+height pass/fail
    assert "crit_ball_zone_ok" in form.fields  # ball zone pass/fail
    assert "crit_weight_g" in form.fields
    assert "crit_no_ir_emission" in form.fields
    assert "crit_top_marker" in form.fields
    assert "result" in form.fields
    assert "notes" in form.fields


def test_vision_form_has_no_weight_field():
    FormClass = build_inspection_form_class("vision")
    form = FormClass()
    assert "crit_weight_g" not in form.fields
