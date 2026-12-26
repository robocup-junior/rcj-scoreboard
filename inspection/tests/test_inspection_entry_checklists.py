"""Entry league inspection checklists (#379), checked against the 2026 rules.

Rule numbers are sections of the RoboCupJunior Soccer Entry Rules 2026 ("Entry rules")
and the General Rules ("General rules").
"""

import datetime
from decimal import Decimal

import pytest
from django.urls import reverse

from core.tests.factories import TeamFactory
from inspection.criteria import (
    resolve_battery,
)
from inspection.forms import build_inspection_form_class
from inspection.library import import_bundled
from inspection.models import Inspection, InspectionResult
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
