"""Numbers in a rule graph: decimal text to an exact fraction and back, and the limits on size."""

import re
from decimal import Decimal
from fractions import Fraction

MAX_DECIMALS = 6
MAX_DIGITS = 40  # digits of any number in a rule graph (numerator and denominator each)
MAX_ROWS = 1000
INT_MAX = 2**31 - 1  # what the score and time columns hold; a whole number setting is at most this
_DECIMAL = re.compile(r"[+-]?(\d+(\.(\d*))?|\.(\d+))")


def whole(value, default=None):
    """``value`` when it is a whole number (not a bool), else ``default``."""
    return value if isinstance(value, int) and not isinstance(value, bool) else default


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
