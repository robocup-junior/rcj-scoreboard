"""Entry league inspection checklists (#379), checked against the 2026 rules.

Rule numbers are sections of the RoboCupJunior Soccer Entry Rules 2026 ("Entry rules")
and the General Rules ("General rules").
"""

import datetime
from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction
from django.urls import reverse

from core.models import League, StaffGrant
from core.tests.factories import LeagueFactory, TeamFactory, UserFactory
from soccer.inspection_criteria import (
    BATTERY,
    BOOL,
    NUMBER,
    TEMPLATES,
    Criterion,
    describe_battery,
    full_charge_limit,
    resolve_battery,
    template_for,
)
from soccer.inspection_forms import LeagueInspectionProfileForm, build_inspection_form_class
from soccer.models import Inspection, InspectionMeasurement, LeagueInspectionProfile
from soccer.tests.factories import LeagueInspectionProfileFactory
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


@pytest.fixture
def inspector_client(client, tournament):
    user = UserFactory()
    StaffGrant.objects.create(user=user, tournament=tournament, role="soccer.inspector")
    client.force_login(user)
    return client


def crit(category, key):
    return next(c for c in template_for(category) if c.key == key)


def entry_bool_criteria():
    return [
        pytest.param(category, c, id=f"{category}-{c.key}-{c.rule}")
        for category in ENTRY
        for c in template_for(category)
        if c.kind == BOOL
    ]


class TestTemplates:
    def test_standard_kit_items_in_order(self):
        assert [c.key for c in template_for("entry_sk")] == [
            "dimensions_ok",
            "weight_g",
            "ball_zone_ok",
            "battery_v",
            "no_voltage_boost",
            "drive_motors",
            "motors_allowed",
            *SHARED_KEYS,
        ]

    def test_infrared_items_in_order(self):
        assert [c.key for c in template_for("entry_ir")] == [
            "dimensions_ok",
            "weight_g",
            "ball_zone_ok",
            "battery_v",
            "voltage_v",
            "boost_contacts_ok",
            "drive_motors",
            *SHARED_KEYS,
        ]

    def test_limits_entry_rules_8_5_1_table(self):
        """[Entry rules 8.5.1] weight 1400 g in both leagues; battery 9 V / 12 V."""
        assert crit("entry_sk", "weight_g").limit == 1400.0
        assert crit("entry_ir", "weight_g").limit == 1400.0
        assert crit("entry_sk", "battery_v").limit == 9.0
        assert crit("entry_ir", "battery_v").limit == 12.0

    def test_limits_motors_and_kicker_boost(self):
        """[Entry rules 1.2, 1.3, 8.5.4, 8.5.5] 2 / 3 drive motors; kicker boost <= 48 V."""
        assert crit("entry_sk", "drive_motors").limit == 2.0
        assert crit("entry_ir", "drive_motors").limit == 3.0
        assert crit("entry_ir", "voltage_v").limit == 48.0

    def test_every_criterion_cites_a_rule(self):
        assert all(c.rule for category in ENTRY for c in template_for(category))

    def test_not_a_2v2_robot_is_a_checklist_item(self):
        """[Entry rules 1.1] Entry robots must not be built for a 2v2 league."""
        for category in ENTRY:
            assert crit(category, "not_22_robot").label == "Not a 2v2 robot"

    def test_no_communication_module_in_the_1v1_leagues(self):
        """The worlds-only communication module is not required in the Entry leagues."""
        for category in ENTRY:
            keys = {c.key for c in template_for(category)}
            assert not {k for k in keys if "module" in k or "comm" in k}

    def test_top_marker_not_required(self):
        """[Entry rules 4.6] Top markers are not required."""
        for category in ENTRY:
            assert "top_marker" not in {c.key for c in template_for(category)}

    def test_infrared_has_no_whitelist_and_allows_a_boost(self):
        """[Entry rules 1.3, 8.5.5] no limitation on motors; a boost is allowed for the kicker."""
        keys = {c.key for c in template_for("entry_ir")}
        assert not keys & {"motors_allowed", "no_voltage_boost"}

    def test_standard_kit_whitelist_is_for_drive_motors_only(self):
        """[Entry rules 8.5.4] dribbler and kicker motors are free."""
        assert "Drive motors" in crit("entry_sk", "motors_allowed").label

    def test_every_category_has_a_template_and_is_offered_for_soccer(self):
        """Guard against adding a Category and forgetting its checklist or its choice."""
        categories = {c.value for c in LeagueInspectionProfile.Category}
        assert categories == set(TEMPLATES)
        soccer = {
            c.value
            for c in LeagueInspectionProfile.CATEGORY_CHOICES_BY_LEAGUE_TYPE[League.Type.SOCCER]
        }
        assert soccer == {"vision", "infrared", *ENTRY}


class TestBooleanCriteria:
    @pytest.mark.parametrize("category, c", entry_bool_criteria())
    def test_yes_passes_no_fails_blank_is_open(self, category, c):
        assert c.evaluate(value_bool=True) is True
        assert c.evaluate(value_bool=False) is False
        assert c.evaluate(value_bool=None) is None


class TestNumberCriteria:
    @pytest.mark.parametrize("category", ENTRY)
    @pytest.mark.parametrize("grams, passes", [(1399, True), (1400, True), (1400.5, False)])
    def test_weight_entry_rules_8_5_1(self, category, grams, passes):
        assert crit(category, "weight_g").evaluate(value_number=grams) is passes

    @pytest.mark.parametrize("motors, passes", [(2, True), (3, False)])
    def test_standard_kit_drive_motors_entry_rules_8_5_4(self, motors, passes):
        assert crit("entry_sk", "drive_motors").evaluate(value_number=motors) is passes

    @pytest.mark.parametrize("motors, passes", [(3, True), (4, False)])
    def test_infrared_drive_motors_entry_rules_8_5_5(self, motors, passes):
        assert crit("entry_ir", "drive_motors").evaluate(value_number=motors) is passes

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
            ("entry_sk", "nimh", 7, "8.4", True),
            ("entry_sk", "alkaline", 6, "9.0", True),
            ("entry_sk", "alkaline", 7, "10.5", False),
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

    @pytest.mark.parametrize(
        "cell_type, limit, expected",
        [
            ("lipo", 11.1, "12.6"),  # 3 cells at 4.2 V
            ("lipo", 12.0, "12.6"),
            ("lipo", 9.0, "8.4"),  # 2 cells
            ("lifepo4", 12.0, "10.95"),  # 3 cells at 3.65 V
            ("nimh", 9.0, "10.15"),  # 7 cells at 1.45 V
        ],
    )
    def test_full_charge_voltage_of_the_allowed_pack(self, cell_type, limit, expected):
        assert full_charge_limit(limit, cell_type) == Decimal(expected)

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

    def test_describe_for_the_history_page(self):
        assert describe_battery({"mode": "nominal"}, Decimal("9.00")) == "9.00 V nominal"
        assert "2 x LiPo" in describe_battery(
            {"mode": "cells", "cell_type": "lipo", "cells": 2}, Decimal("7.40")
        )
        assert "tolerance 10%" in describe_battery(
            {"mode": "measured", "tolerance_pct": "10"}, Decimal("9.60")
        )
        assert "full charge of LiPo" in describe_battery(
            {"mode": "measured", "cell_type": "lipo"}, Decimal("12.50")
        )

    def test_battery_is_a_battery_kind(self):
        assert crit("entry_sk", "battery_v").kind == BATTERY
        assert crit("entry_sk", "drive_motors").kind == NUMBER


def entry_form(category, **data):
    return build_inspection_form_class(category)(data)


class TestRecordForm:
    def test_pass_refused_with_three_drive_motors_in_standard_kit(self):
        """[Entry rules 8.5.4] at most two drive motors."""
        form = entry_form("entry_sk", crit_drive_motors="3", result="pass")
        assert not form.is_valid()
        assert "Drive motors" in str(form.non_field_errors())

    def test_pass_allowed_with_three_drive_motors_in_infrared(self):
        assert entry_form("entry_ir", crit_drive_motors="3", result="pass").is_valid()

    def test_pass_refused_for_an_overweight_entry_robot(self):
        """[Entry rules 8.5.1] 1400 g."""
        form = entry_form("entry_ir", crit_weight_g="1400.5", result="pass")
        assert not form.is_valid()

    def test_pass_refused_for_a_2v2_robot(self):
        """[Entry rules 1.1]."""
        assert not entry_form("entry_sk", crit_not_22_robot="false", result="pass").is_valid()

    def test_pass_refused_when_battery_cells_exceed_the_limit(self):
        form = entry_form(
            "entry_sk", crit_battery_v_cell_type="lipo", crit_battery_v_cells="3", result="pass"
        )
        assert not form.is_valid()
        assert "Battery" in str(form.non_field_errors())

    def test_pass_allowed_for_a_measured_battery_within_tolerance(self):
        form = entry_form(
            "entry_ir",
            crit_battery_v_measured="12.6",
            crit_battery_v_cell_type="lipo",
            result="pass",
        )
        assert form.is_valid()

    def test_pass_refused_for_a_measured_battery_above_full_charge(self):
        form = entry_form(
            "entry_ir",
            crit_battery_v_measured="12.8",
            crit_battery_v_cell_type="lipo",
            result="pass",
        )
        assert not form.is_valid()

    def test_pass_allowed_for_a_measured_battery_within_a_percent_tolerance(self):
        form = entry_form(
            "entry_ir", crit_battery_v_measured="12.6", crit_battery_v_tolerance="5", result="pass"
        )
        assert form.is_valid()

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

    def test_rows_hold_the_resolved_battery(self):
        form = entry_form(
            "entry_sk", crit_battery_v_cell_type="lipo", crit_battery_v_cells="2", result="fail"
        )
        assert form.is_valid()
        row = next(r for r in form.measurement_rows() if r[0].key == "battery_v")
        assert row[1]["value_number"] == Decimal("7.4")
        assert (row[2], row[3]["mode"]) == (True, "cells")


@pytest.mark.django_db
class TestProfileModel:
    @pytest.mark.parametrize("category", ENTRY)
    def test_database_accepts_entry_categories(self, category):
        LeagueInspectionProfileFactory(category=category, robots_per_team=1)

    def test_database_still_rejects_unknown_categories(self):
        with pytest.raises(IntegrityError), transaction.atomic():
            LeagueInspectionProfileFactory(category="lightweight")

    def test_entry_is_one_robot_per_team(self):
        for category in ENTRY:
            assert LeagueInspectionProfile.default_robots_per_team_for_category(category) == 1
        assert LeagueInspectionProfile.default_robots_per_team_for_category("vision") is None

    @pytest.mark.parametrize("category, robots", [("entry_sk", 1), ("entry_ir", 1)])
    def test_profile_form_defaults_entry_to_one_robot_when_left_out(self, category, robots):
        league = LeagueFactory()
        form = LeagueInspectionProfileForm({"category": category}, league=league)
        assert form.is_valid(), form.errors
        assert form.cleaned_data["robots_per_team"] == robots

    def test_profile_form_requires_robots_for_the_2v2_categories(self):
        form = LeagueInspectionProfileForm({"category": "vision"}, league=LeagueFactory())
        assert not form.is_valid()
        assert "robots_per_team" in form.errors

    def test_profile_form_offers_the_entry_categories(self):
        form = LeagueInspectionProfileForm(league=LeagueFactory())
        assert {"entry_sk", "entry_ir"} <= {v for v, _label in form.fields["category"].choices}


@pytest.mark.django_db
class TestPages:
    def url(self, name, league, **extra):
        return reverse(
            name, kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, **extra}
        )

    def test_saving_the_profile_returns_to_the_league_page(self, host_client, league):
        resp = host_client.post(
            self.url("soccer:inspection_profile", league),
            {"category": "entry_ir", "robots_per_team": 1},
        )
        assert resp.status_code == 302
        assert resp.url == self.url("tournament:league_detail", league)
        assert LeagueInspectionProfile.objects.get(league=league).category == "entry_ir"

    def test_record_and_review_an_entry_robot(self, inspector_client, league):
        LeagueInspectionProfileFactory(league=league, category="entry_sk", robots_per_team=1)
        team = TeamFactory(league=league)
        url = self.url("soccer:robot_inspection", league, team_pk=team.pk, number=1)
        page = inspector_client.get(url).content.decode()
        assert "Not a 2v2 robot" in page and "Entry rules 8.5.1" in page
        data = {
            "crit_battery_v_cell_type": "lipo",
            "crit_battery_v_cells": "2",
            "crit_weight_g": "1300",
            "crit_drive_motors": "2",
            "result": "pass",
        }
        assert inspector_client.post(url, data).status_code == 302
        battery = InspectionMeasurement.objects.get(
            inspection__robot__team=team, criterion_key="battery_v"
        )
        assert (battery.value_number, battery.passed) == (Decimal("7.40"), True)
        assert battery.inputs == {"mode": "cells", "cell_type": "lipo", "cells": 2}

        # Editing shows the inspector's own inputs again, not the computed voltage.
        again = inspector_client.get(url).content.decode()
        assert 'name="crit_battery_v_cells"' in again and 'value="2"' in again
        yesterday = Inspection.objects.get().inspection_date - datetime.timedelta(days=1)
        with unlogged_writes("test data: the inspection is moved to yesterday"):
            Inspection.objects.update(inspection_date=yesterday)
        history = inspector_client.get(url, {"date": yesterday.isoformat()}).content.decode()
        assert "2 x LiPo" in history and "7.40 V nominal" in history

    def test_measured_battery_roundtrips(self, inspector_client, league):
        LeagueInspectionProfileFactory(league=league, category="entry_ir", robots_per_team=1)
        team = TeamFactory(league=league)
        url = self.url("soccer:robot_inspection", league, team_pk=team.pk, number=1)
        data = {
            "crit_battery_v_measured": "12.60",
            "crit_battery_v_cell_type": "lipo",
            "result": "pass",
        }
        assert inspector_client.post(url, data).status_code == 302
        battery = InspectionMeasurement.objects.get(criterion_key="battery_v")
        assert (battery.value_number, battery.passed) == (Decimal("12.60"), True)
        again = inspector_client.get(url).content.decode()
        assert 'value="lipo" selected' in again or 'selected value="lipo"' in again
