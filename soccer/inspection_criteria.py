"""Built-in, rules-derived inspection criteria templates (soccer)."""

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
