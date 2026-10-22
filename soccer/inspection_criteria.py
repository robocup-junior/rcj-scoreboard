"""Built-in, rules-derived inspection criteria templates per league category."""

from dataclasses import dataclass

NUMBER = "number"
BOOL = "bool"


@dataclass(frozen=True)
class Criterion:
    """NUMBER passes when ``value <= limit`` (always, if no limit); BOOL when ``value == expected``."""

    key: str
    label: str
    kind: str
    unit: str = ""
    limit: float | None = None
    expected: bool = True

    def values(self, raw):
        """``raw`` as the ``value_number`` / ``value_bool`` pair for this criterion's kind."""
        is_number = self.kind == NUMBER
        return {
            "value_number": raw if is_number else None,
            "value_bool": None if is_number else raw,
        }

    def evaluate(self, *, value_number=None, value_bool=None):
        """True/False, or None when the value is missing."""
        if self.kind == BOOL:
            return None if value_bool is None else value_bool == self.expected
        if value_number is None:
            return None
        return self.limit is None or float(value_number) <= self.limit


_SOCCER_SHARED = (
    Criterion("voltage_v", "Voltage (max)", NUMBER, "V", limit=48.0),
    Criterion("top_marker", "Top marker present", BOOL),
    Criterion("handle", "Handle present", BOOL),
    Criterion("kicker_compliant", "Kicker compliant", BOOL),
    Criterion("colors_ok", "No interfering colours/lights", BOOL),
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
    "rescue": (),
    "onstage": (),
}


def template_for(category: str) -> tuple[Criterion, ...]:
    return TEMPLATES[category]
