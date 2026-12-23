"""Entry league inspection checklists (#379), checked against the 2026 rules.

Rule numbers are sections of the RoboCupJunior Soccer Entry Rules 2026 ("Entry rules")
and the General Rules ("General rules").
"""

import datetime
from decimal import Decimal

import pytest
from django.urls import reverse

from core.models import League
from core.tests.factories import TeamFactory
from inspection.criteria import (
    BATTERY,
    Criterion,
    full_charge_limit,
    resolve_battery,
)
from inspection.forms import build_inspection_form_class
from inspection.library import bundled, import_bundled
from inspection.models import Inspection, InspectionResult, LeagueInspection
from inspection.tests.factories import (
    LeagueInspectionFactory,
    criteria_for,
    passing_answers,
    robot_url,
)
from tests.audit_guard import unlogged_writes

ENTRY = ("entry_sk", "entry_ir")
SHARED_KEYS = [
    "kicker_compliant",
    "no_ir_emission",
    "no_ir_reflective",
    "colors_ok",
    "handle",
    "protection_ok",
    "battery_ok",
    "not_22_robot",
]


def crit(category, key):
    return next(c for c in criteria_for(category) if c.key == key)


class TestTemplates:
    @pytest.mark.sweep
    def test_every_category_has_a_template_and_is_offered_for_soccer(self):
        """Guard against adding a Category and forgetting its checklist or its choice."""
        categories = {c.value for c in LeagueInspection.Category}
        assert categories - {"onstage"} == {t["template_key"] for t in bundled()}
        soccer = {
            c.value for c in LeagueInspection.CATEGORY_CHOICES_BY_LEAGUE_TYPE[League.Type.SOCCER]
        }
        assert soccer == {"vision", "infrared", *ENTRY}


class TestBooleanCriteria:
    @pytest.mark.sweep
    def test_yes_passes_no_fails_blank_is_open(self):
        c = crit("entry_sk", "dimensions_ok")
        assert c.evaluate(value_bool=True) is True
        assert c.evaluate(value_bool=False) is False
        assert c.evaluate(value_bool=None) is None


class TestNumberCriteria:
    @pytest.mark.sweep
    @pytest.mark.parametrize("grams, passes", [(1399, True), (1400, True), (1400.5, False)])
    def test_weight_entry_rules_8_5_1(self, grams, passes):
        assert crit("entry_sk", "weight_g").evaluate(value_number=grams) is passes

    @pytest.mark.sweep
    @pytest.mark.parametrize("motors, passes", [(2, True), (3, False)])
    def test_standard_kit_drive_motors_entry_rules_8_5_4(self, motors, passes):
        assert crit("entry_sk", "drive_motors").evaluate(value_number=motors) is passes

    @pytest.mark.sweep
    @pytest.mark.parametrize("motors, passes", [(3, True), (4, False)])
    def test_infrared_drive_motors_entry_rules_8_5_5(self, motors, passes):
        assert crit("entry_ir", "drive_motors").evaluate(value_number=motors) is passes

    @pytest.mark.sweep
    @pytest.mark.parametrize("volts, passes", [(48, True), (48.5, False), (None, None)])
    def test_infrared_kicker_boost_voltage_entry_rules_8_5_5(self, volts, passes):
        """A robot without a boost leaves it blank, which does not fail."""
        assert crit("entry_ir", "voltage_v").evaluate(value_number=volts) is passes


class TestBattery:
    """[Entry rules 8.5.1, 8.5.4, 8.5.5] nominal battery voltage: 9 V (SK), 12 V (IR)."""

    def verdict(self, category, **inputs):
        c = crit(category, "battery_v")
        volts, tolerance, max_allowed, _inputs = resolve_battery(limit=c.limit, **inputs)
        return c.evaluate(value_number=volts, tolerance_pct=tolerance, max_allowed=max_allowed)

    @pytest.mark.parametrize(
        "category, cell_type, cells, volts, passes",
        [
            ("entry_sk", "lipo", 2, "7.4", True),
            ("entry_sk", "lipo", 3, "11.1", False),
            ("entry_ir", "lipo", 3, "11.1", True),
            ("entry_ir", "lipo", 4, "14.8", False),
            ("entry_ir", "lifepo4", 3, "9.6", True),
        ],
    )
    def test_by_cell_type_and_count_computes_the_nominal_voltage(
        self, category, cell_type, cells, volts, passes
    ):
        computed, tolerance, _max, inputs = resolve_battery(cell_type=cell_type, cells=cells)
        assert (computed, tolerance) == (Decimal(volts), None)
        assert inputs == {"mode": "cells", "cell_type": cell_type, "cells": cells}
        assert self.verdict(category, cell_type=cell_type, cells=cells) is passes

    @pytest.mark.sweep
    @pytest.mark.parametrize(
        "category, nominal, passes",
        [
            ("entry_sk", 9, True),
            ("entry_sk", 9.6, False),
            ("entry_ir", 12, True),
            ("entry_ir", 12.1, False),
        ],
    )
    def test_by_typed_nominal_voltage(self, category, nominal, passes):
        assert self.verdict(category, nominal=nominal) is passes

    @pytest.mark.sweep
    @pytest.mark.parametrize(
        "category, measured, tolerance, passes",
        [
            ("entry_sk", 9.6, 10, True),  # fresh 9 V block reads above 9 V
            ("entry_sk", 9.9, 10, True),
            ("entry_sk", 9.91, 10, False),
            ("entry_sk", 9.6, 0, False),
            ("entry_ir", 12.6, 5, True),  # fully charged 3S LiPo
            ("entry_ir", 12.7, 5, False),
        ],
    )
    def test_by_measured_voltage_with_a_tolerance(self, category, measured, tolerance, passes):
        assert (
            self.verdict(category, measured=Decimal(str(measured)), tolerance_pct=tolerance)
            is passes
        )

    @pytest.mark.sweep
    @pytest.mark.parametrize(
        "cell_type, limit, expected",
        [
            ("lipo", 11.1, "12.6"),  # 3 cells at 4.2 V
            ("lipo", 9.0, "8.4"),  # 2 cells
            ("lifepo4", 12.0, "10.95"),  # 3 cells at 3.65 V
            ("nimh", 9.0, "10.15"),  # 7 cells at 1.45 V
        ],
    )
    def test_full_charge_voltage_of_the_allowed_pack(self, cell_type, limit, expected):
        assert full_charge_limit(limit, cell_type) == Decimal(expected)

    @pytest.mark.sweep
    @pytest.mark.parametrize("measured, passes", [(12.5, True), (12.6, True), (12.8, False)])
    def test_measured_defaults_to_the_full_charge_voltage(self, measured, passes):
        """A 3S LiPo (11.1 V nominal limit) may read up to 12.6 V when fully charged."""
        limit_11_1 = Criterion("battery_v", "Battery", BATTERY, "V", limit=11.1)
        volts, tolerance, max_allowed, inputs = resolve_battery(
            measured=Decimal(str(measured)), cell_type="lipo", limit=11.1
        )
        assert inputs == {"mode": "measured", "cell_type": "lipo"}
        verdict = limit_11_1.evaluate(
            value_number=volts, tolerance_pct=tolerance, max_allowed=max_allowed
        )
        assert verdict is passes

    def test_measured_without_cell_type_or_tolerance_is_refused(self):
        with pytest.raises(ValueError):
            resolve_battery(measured=Decimal("12.5"), limit=11.1)

    def test_percent_setting_requires_the_tolerance(self):
        with pytest.raises(ValueError):
            resolve_battery(
                measured=Decimal("12.5"), cell_type="lipo", limit=11.1, measured_allowance="percent"
            )
        assert resolve_battery(
            measured=Decimal("12.5"),
            tolerance_pct=Decimal("15"),
            limit=11.1,
            measured_allowance="percent",
        )[1] == Decimal("15")

    @pytest.mark.sweep
    def test_a_typed_tolerance_overrides_the_full_charge_default(self):
        assert self.verdict(
            "entry_ir", measured=Decimal("12.6"), cell_type="", tolerance_pct=Decimal("5")
        )

    def test_nothing_entered_is_not_recorded(self):
        assert resolve_battery() == (None, None, None, {})
        assert crit("entry_sk", "battery_v").evaluate(value_number=None) is None

    @pytest.mark.parametrize(
        "inputs",
        [
            {"cell_type": "lipo", "cells": 2, "nominal": 7.4},
            {"nominal": 7.4, "measured": 8.0, "tolerance_pct": 5},
            {"cell_type": "lipo"},
            {"cells": 2},
            {"measured": 8.0},
            {"tolerance_pct": 5},
            {"cells": 2, "cell_type": "lipo", "tolerance_pct": 5},
            {"nominal": 7.4, "cell_type": "lipo"},
        ],
    )
    def test_mixed_or_incomplete_entries_are_refused(self, inputs):
        with pytest.raises(ValueError):
            resolve_battery(**inputs)


def entry_form(category, **data):
    return build_inspection_form_class(category)(data)


def answered(category, **data):
    """Every item of ``category`` answered with a pass, then ``data`` on top. A battery given
    another way drops the nominal voltage (one way only)."""
    answers = passing_answers(category)
    if any(key.startswith("crit_battery_v_") for key in data):
        answers.pop("crit_battery_v", None)
    return {**answers, **data}


def assert_refused_for(form, category, key):
    """``form`` is refused, and only because Pass contradicts the failing item ``key``."""
    label = next(c.label for c in filter(None, criteria_for(category)) if c.key == key)
    assert not form.is_valid()
    assert list(form.non_field_errors()) == [
        f"Result 'Pass' contradicts the failing measurement '{label}'. "
        "Record Fail, or Conditional for an explicit override."
    ]


@pytest.mark.django_db
class TestRecordForm:
    @pytest.fixture(autouse=True)
    def library(self):
        # The rulebook checks are read from the library; provisioning loads it, a bare form does not.
        import_bundled()

    @pytest.mark.sweep
    def test_pass_refused_with_three_drive_motors_in_standard_kit(self):
        """[Entry rules 8.5.4] at most two drive motors."""
        form = entry_form("entry_sk", **answered("entry_sk", crit_drive_motors="3", result="pass"))
        assert_refused_for(form, "entry_sk", "drive_motors")

    @pytest.mark.sweep
    def test_pass_refused_for_an_overweight_entry_robot(self):
        """[Entry rules 8.5.1] 1400 g."""
        form = entry_form("entry_ir", **answered("entry_ir", crit_weight_g="1400.5", result="pass"))
        assert_refused_for(form, "entry_ir", "weight_g")

    @pytest.mark.sweep
    def test_pass_refused_for_a_2v2_robot(self):
        """[Entry rules 1.1]."""
        data = answered("entry_sk", crit_not_22_robot="false", result="pass")
        assert_refused_for(entry_form("entry_sk", **data), "entry_sk", "not_22_robot")

    @pytest.mark.sweep
    def test_pass_refused_when_battery_cells_exceed_the_limit(self):
        data = answered(
            "entry_sk", crit_battery_v_cell_type="lipo", crit_battery_v_cells="3", result="pass"
        )
        assert_refused_for(entry_form("entry_sk", **data), "entry_sk", "battery_v")

    def test_pass_refused_for_a_measured_battery_above_full_charge(self):
        data = answered(
            "entry_ir",
            crit_battery_v_measured="12.8",
            crit_battery_v_cell_type="lipo",
            result="pass",
        )
        assert_refused_for(entry_form("entry_ir", **data), "entry_ir", "battery_v")

    def test_conditional_overrides_a_failing_battery(self):
        form = entry_form(
            "entry_sk", crit_battery_v="12", result="conditional", conditions="Swap the pack"
        )
        assert form.is_valid()

    def test_two_battery_methods_are_a_form_error(self):
        form = entry_form(
            "entry_sk",
            crit_battery_v="9",
            crit_battery_v_cell_type="lipo",
            crit_battery_v_cells="2",
            result="fail",
        )
        assert not form.is_valid()
        assert "crit_battery_v" in form.errors


@pytest.mark.django_db
class TestPages:
    def url(self, name, league, **extra):
        return reverse(
            name, kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, **extra}
        )

    def test_record_and_review_an_entry_robot(self, inspector_client, league):
        LeagueInspectionFactory(league=league, category="entry_sk", robots_per_team=1)
        team = TeamFactory(league=league)
        url = robot_url(team, 1)
        page = inspector_client.get(robot_url(team, 1, new=1)).content.decode()
        assert "Not a 2v2 robot" in page and "Entry rules 8.5.1" in page
        data = answered(
            "entry_sk",
            crit_battery_v_cell_type="lipo",
            crit_battery_v_cells="2",
            crit_weight_g="1300",
            crit_drive_motors="2",
            result="pass",
        )
        assert inspector_client.post(url, data).status_code == 302
        battery = InspectionResult.objects.get(
            inspection__robot__team=team, criterion_key="battery_v"
        )
        assert (battery.value_number, battery.passed) == (Decimal("7.40"), True)
        assert battery.inputs == {"mode": "cells", "cell_type": "lipo", "cells": 2}

        # A recorded inspection is shown read-only (IN-04.ro-1), the inspector's inputs as given.
        record = Inspection.objects.get()
        again = inspector_client.get(robot_url(team, 1, inspection=record.pk)).content.decode()
        assert 'name="crit_battery_v_cells"' not in again and "2 x LiPo" in again
        yesterday = record.inspection_date - datetime.timedelta(days=1)
        with unlogged_writes("test data: the inspection is moved to yesterday"):
            Inspection.objects.update(inspection_date=yesterday)
        history = inspector_client.get(robot_url(team, 1, inspection=record.pk)).content.decode()
        assert "2 x LiPo" in history and "7.40 V nominal" in history
