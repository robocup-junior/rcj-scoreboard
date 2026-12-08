"""Decimal text to thousandths and back (factors and fractions are stored as integers)."""

import re
from decimal import Decimal, InvalidOperation
from fractions import Fraction

MAX_DECIMALS = 6
MAX_DIGITS = 40  # digits of any number in a rule graph (numerator and denominator each)
MAX_ROWS = 1000
_DECIMAL = re.compile(r"[+-]?(\d+(\.(\d*))?|\.(\d+))")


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


def parse_decimal(text) -> Fraction:
    """An exact number from an int or text such as ``"1.4"`` (a comma works too).

    At most 6 decimals and ``MAX_DIGITS`` digits; anything else raises ``ValueError`` with a plain
    sentence. No float."""
    if isinstance(text, bool) or not isinstance(text, int | str):
        raise ValueError("That is not a number.")
    if isinstance(text, int):
        if abs(text) >= 10**MAX_DIGITS:
            raise ValueError(f"A number has at most {MAX_DIGITS} digits.")
        return Fraction(text)
    shown = text.strip().replace(",", ".")
    match = _DECIMAL.fullmatch(shown)
    if not match:
        raise ValueError(f"'{text}' is not a number.")
    if len(match.group(3) or match.group(4) or "") > MAX_DECIMALS:
        raise ValueError(f"'{text}' has more than {MAX_DECIMALS} decimals.")
    if sum(c.isdigit() for c in shown) > MAX_DIGITS:
        raise ValueError(f"'{text[:12]}…' has more than {MAX_DIGITS} digits.")
    return Fraction(Decimal(shown))


def decimal_text(value: Fraction) -> str:
    """A number of at most 6 decimals as plain text without trailing zeros: ``1.4``, ``5``, ``-0.05``."""
    whole, part = divmod(
        abs(value.numerator) * 10**MAX_DECIMALS // value.denominator, 10**MAX_DECIMALS
    )
    text = str(whole) + (f".{part:0{MAX_DECIMALS}d}".rstrip("0") if part else "")
    return f"-{text}" if value < 0 and (whole or part) else text
