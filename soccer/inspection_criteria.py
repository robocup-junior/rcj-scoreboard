"""Built-in, rules-derived inspection criteria templates per league category."""

from dataclasses import dataclass
from decimal import Decimal

NUMBER = "number"
BOOL = "bool"
# A battery voltage that can be entered three ways (see ``resolve_battery``). Stored like a
# NUMBER (``value_number`` in volts); the way it was entered goes in ``inputs``.
BATTERY = "battery"

RULES = "RoboCupJunior Soccer Rules 2026 / Soccer Entry Rules 2026"


@dataclass(frozen=True)
class Criterion:
    """NUMBER passes when ``value <= limit`` (always, if no limit); BOOL when ``value == expected``."""

    key: str
    label: str
    kind: str
    unit: str = ""
    limit: float | None = None
    expected: bool = True
    # Rule section shown as help text on the inspection form, e.g. "Entry rules 8.5.1".
    rule: str = ""

    @property
    def is_numeric(self):
        return self.kind in (NUMBER, BATTERY)

    def values(self, raw):
        """``raw`` as the ``value_number`` / ``value_bool`` pair for this criterion's kind."""
        is_number = self.is_numeric
        return {
            "value_number": raw if is_number else None,
            "value_bool": None if is_number else raw,
        }

    def evaluate(self, *, value_number=None, value_bool=None, tolerance_pct=None):
        """True/False, or None when the value is missing.

        ``tolerance_pct`` widens a numeric limit (a measured, freshly charged battery reads
        above its nominal voltage).
        """
        if self.kind == BOOL:
            return None if value_bool is None else value_bool == self.expected
        if value_number is None:
            return None
        if self.limit is None:
            return True
        allowed = self.limit * (1 + float(tolerance_pct or 0) / 100)
        return float(value_number) <= allowed


# Nominal volts per cell. A charged cell reads higher; the rules limit the *nominal* voltage.
CELL_TYPES = {
    "lipo": ("LiPo / Li-ion (3.7 V per cell)", Decimal("3.7")),
    "lifepo4": ("LiFePO4 (3.2 V per cell)", Decimal("3.2")),
    "nimh": ("NiMH / NiCd (1.2 V per cell)", Decimal("1.2")),
    "alkaline": ("Alkaline (1.5 V per cell)", Decimal("1.5")),
}
MAX_BATTERY_CELLS = 12


def resolve_battery(*, nominal=None, cell_type="", cells=None, measured=None, tolerance_pct=None):
    """The battery voltage from whichever of the three inputs was filled in.

    1. ``cell_type`` and ``cells``: the nominal voltage is computed.
    2. ``nominal``: the nominal voltage typed from the pack's label.
    3. ``measured`` with ``tolerance_pct``: a meter reading that may exceed the limit by
       the tolerance.

    Returns ``(volts, tolerance_pct, inputs)``, or ``(None, None, {})`` when nothing was
    entered. Raises ``ValueError`` when the inputs mix methods or are incomplete.
    """
    by_cells = bool(cell_type) or cells is not None
    by_nominal = nominal is not None
    by_measured = measured is not None or tolerance_pct is not None
    if by_cells + by_nominal + by_measured > 1:
        raise ValueError("Enter the battery one way only: cells, nominal voltage or measured.")
    if by_cells:
        if not cell_type or cells is None:
            raise ValueError("Give both the cell type and the number of cells.")
        volts = CELL_TYPES[cell_type][1] * int(cells)
        return volts, None, {"mode": "cells", "cell_type": cell_type, "cells": int(cells)}
    if by_nominal:
        return nominal, None, {"mode": "nominal"}
    if by_measured:
        if measured is None or tolerance_pct is None:
            raise ValueError("Give both the measured voltage and the tolerance.")
        return measured, tolerance_pct, {"mode": "measured", "tolerance_pct": str(tolerance_pct)}
    return None, None, {}


def describe_battery(inputs, volts):
    """One line for the read-only history, from a stored measurement's ``inputs``."""
    mode = (inputs or {}).get("mode")
    if volts is None:
        return ""
    if mode == "cells":
        name = CELL_TYPES.get(inputs.get("cell_type"), (inputs.get("cell_type"),))[0]
        return f"{inputs.get('cells')} x {name} = {volts} V nominal"
    if mode == "measured":
        return f"{volts} V measured, tolerance {inputs.get('tolerance_pct')}%"
    return f"{volts} V nominal"


_SOCCER_SHARED = (
    Criterion("voltage_v", "Voltage (max)", NUMBER, "V", limit=48.0),
    Criterion("top_marker", "Top marker present", BOOL),
    Criterion("handle", "Handle present", BOOL),
    Criterion("kicker_compliant", "Kicker compliant", BOOL),
    Criterion("colors_ok", "No interfering colours/lights", BOOL),
)

# Entry leagues. Rule numbers are sections of the RoboCupJunior Soccer Entry Rules 2026
# ([ENT], "Last updated 2026-03-18"); "Entry rules 8.5.1" etc. below. Dimensions and ball
# zone are gauge verdicts like the 2:2 leagues. Not checked here on purpose: top marker
# (4.6, not required), agility (4.4), originality and programming (8.5.6-8.5.7), the
# competition cap (1.4), and the worlds-only communication module (not required in 1v1).
_ENTRY_SHARED = (
    Criterion(
        "kicker_compliant",
        "Kicker passes the field test (or no kicker)",
        BOOL,
        rule="Entry rules 8.5.3, 8.5.8, App. B",
    ),
    Criterion(
        "no_ir_emission",
        "No IR-emitting components (ToF, LiDAR, IR sensors or LEDs)",
        BOOL,
        rule="Entry rules 8.5.2 (both Entry leagues)",
    ),
    Criterion(
        "no_ir_reflective",
        "No visible IR-reflective surfaces (paint matte)",
        BOOL,
        rule="Entry rules 8.5.2",
    ),
    Criterion(
        "colors_ok",
        "No visible yellow/blue, no interfering lights",
        BOOL,
        rule="Entry rules 4.2",
    ),
    Criterion(
        "handle",
        "Handle present (lift from at least 5 cm above the robot)",
        BOOL,
        rule="Entry rules 4.5",
    ),
    Criterion(
        "protection_ok",
        "Active parts protected; driven dribbler gears covered",
        BOOL,
        rule="Entry rules 8.5.6",
    ),
    Criterion("battery_ok", "No swollen or damaged batteries", BOOL, rule="Entry rules 8.5.6"),
    Criterion("not_22_robot", "Not a 2v2 robot", BOOL, rule="Entry rules 1.1"),
)

# Dimensions and ball zone are gauge verdicts (pass/fail with the limit in the label).
# Rescue and OnStage deliberately have no criteria: result, notes and photos only.
TEMPLATES = {
    "vision": (
        Criterion("dimensions_ok", "Diameter & height ≤ 18 cm", BOOL),
        Criterion("ball_zone_ok", "Ball-capturing zone ≤ 1.5 cm", BOOL),
        *_SOCCER_SHARED,
    ),
    "infrared": (
        Criterion("dimensions_ok", "Diameter & height ≤ 22 cm", BOOL),
        Criterion("weight_g", "Weight (max)", NUMBER, "g", limit=1500.0),
        Criterion("ball_zone_ok", "Ball-capturing zone ≤ 1.5 cm", BOOL),
        Criterion("no_ir_emission", "No IR-emitting components", BOOL),
        *_SOCCER_SHARED,
    ),
    "entry_sk": (
        Criterion(
            "dimensions_ok",
            "Fits in a 22.4 cm cube, height ≤ 22.4 cm (handle may stick out)",
            BOOL,
            rule="Entry rules 8.5.1, 4.5",
        ),
        Criterion(
            "weight_g",
            "Weight (max), handle included",
            NUMBER,
            "g",
            limit=1400.0,
            rule="Entry rules 8.5.1, 1.2, 8.5.4",
        ),
        Criterion("ball_zone_ok", "Ball-capturing zone ≤ 3.0 cm", BOOL, rule="Entry rules 8.5.1"),
        Criterion(
            "battery_v",
            "Battery nominal voltage (max 9 V)",
            BATTERY,
            "V",
            limit=9.0,
            rule="Entry rules 8.5.1, 8.5.4",
        ),
        Criterion(
            "no_voltage_boost",
            "No voltage pump (boost) circuits",
            BOOL,
            rule="Entry rules 8.5.4",
        ),
        Criterion(
            "drive_motors",
            "Drive motors (max)",
            NUMBER,
            limit=2.0,
            rule="Entry rules 1.2, 8.5.4 (dribbler and kicker motors are free)",
        ),
        Criterion(
            "motors_allowed",
            "Drive motors on the motor whitelist (or approved by the organizers)",
            BOOL,
            rule="Entry rules 1.2, 8.5.4, App. C",
        ),
        *_ENTRY_SHARED,
    ),
    "entry_ir": (
        Criterion(
            "dimensions_ok",
            "Diameter & height ≤ 22 cm (handle may stick out)",
            BOOL,
            rule="Entry rules 8.5.1, 4.5",
        ),
        Criterion(
            "weight_g",
            "Weight (max), handle included",
            NUMBER,
            "g",
            limit=1400.0,
            rule="Entry rules 8.5.1, 1.3",
        ),
        Criterion("ball_zone_ok", "Ball-capturing zone ≤ 3.0 cm", BOOL, rule="Entry rules 8.5.1"),
        Criterion(
            "battery_v",
            "Battery nominal voltage (max 12 V)",
            BATTERY,
            "V",
            limit=12.0,
            rule="Entry rules 8.5.1, 8.5.5",
        ),
        Criterion(
            "voltage_v",
            "Kicker boost voltage (max; blank if none)",
            NUMBER,
            "V",
            limit=48.0,
            rule="Entry rules 8.5.5, General rules 1.3.2",
        ),
        Criterion(
            "boost_contacts_ok",
            "Boost measurable, test contacts protected (or no boost)",
            BOOL,
            rule="Entry rules 8.5.5",
        ),
        Criterion(
            "drive_motors",
            "Drive motors (max)",
            NUMBER,
            limit=3.0,
            rule="Entry rules 1.3, 8.5.5 (no motor whitelist)",
        ),
        *_ENTRY_SHARED,
    ),
    "rescue": (),
    "onstage": (),
}


def template_for(category: str) -> tuple[Criterion, ...]:
    return TEMPLATES[category]
