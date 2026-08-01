"""Built-in inspection criteria templates."""

from dataclasses import dataclass

NUMBER = "number"
BOOL = "bool"


@dataclass(frozen=True)
class Criterion:
    """One inspectable property.

    NUMBER criteria record a measured value and pass when value <= limit
    (or always, if limit is None). BOOL criteria record a checkbox and pass
    when value == expected.
    """

    key: str
    label: str
    kind: str
    unit: str = ""
    limit: float | None = None
    expected: bool = True

    def evaluate(self, *, value_number=None, value_bool=None):
        """Return True/False, or None when the value is missing (unknown)."""
        if self.kind == NUMBER:
            if value_number is None:
                return None
            if self.limit is None:
                return True
            return float(value_number) <= self.limit
        if self.kind == BOOL:
            if value_bool is None:
                return None
            return value_bool == self.expected
        return None


# Shared across Soccer categories (rules 6.1.x safety, 3.5 marker,
# 3.4 handle, 6.2.3 kicker, 3.1 colours/lights).
_SOCCER_SHARED = (
    Criterion("voltage_v", "Voltage (max)", NUMBER, "V", limit=48.0),
    Criterion("top_marker", "Top marker present", BOOL),
    Criterion("handle", "Handle present", BOOL),
    Criterion("kicker_compliant", "Kicker compliant", BOOL),
    Criterion("colors_ok", "No interfering colours/lights", BOOL),
)

# Rule 6.2.1 dimensions differ by Soccer category. Diameter and height
# collapse into one pass/fail (#63), and the ball-capturing zone is a
# pass/fail (#65): scrutineers record a verdict against a gauge rather
# than typing a measurement, so these are BOOL with the rule limit
# embedded in the label.
#
# Rescue and OnStage currently need the shared inspection/photo workflow
# without rules-specific measurements: their templates are deliberately
# empty, leaving the inspector's result/notes plus robot photos.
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
    "rescue": (),
    "onstage": (),
}


def template_for(category: str) -> tuple[Criterion, ...]:
    """Ordered criteria for a category. Raises KeyError on unknown category."""
    return TEMPLATES[category]
