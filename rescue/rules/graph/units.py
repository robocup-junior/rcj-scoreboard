"""Decimal text to thousandths and back (factors and fractions are stored as integers)."""

from decimal import Decimal, InvalidOperation


def to_milli(text) -> int:
    """``"1.25"`` as 1250. More than three decimals is refused, never rounded."""
    try:
        value = Decimal(str(text).strip().replace(",", ".")) * 1000
    except InvalidOperation:
        raise ValueError(f"'{text}' is not a number.") from None
    if not value.is_finite():
        raise ValueError(f"'{text}' is not a number.")
    if value != value.to_integral_value():
        raise ValueError(f"'{text}' has more than 3 decimals.")
    return int(value)


def from_milli(milli: int) -> str:
    text = format(Decimal(milli) / 1000, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text
