"""How the venue requirements write a number and the way a line is counted."""

from decimal import Decimal

_PER = {
    "area": ("competition area", "competition areas"),
    "team": ("team", "teams"),
    "member": ("team member", "team members"),
    "day": ("day", "days"),
    "parent": ("one", ""),
}
_UNITS = {"m": "m", "m2": "m²"}


def plain(number) -> str:
    """``2`` for ``Decimal("2.00")``, ``1.5`` for ``Decimal("1.50")``; ``""`` for None."""
    if number is None:
        return ""
    number = Decimal(number)
    if number == number.to_integral_value():
        return str(int(number))
    return str(number.normalize())


def amount(number, unit: str) -> str:
    """A number with its unit: ``12``, ``4.5 m``."""
    suffix = _UNITS.get(unit)
    return f"{plain(number)} {suffix}" if suffix else plain(number)


def counting(quantity, basis: str, per_n: int, spare, unit: str) -> str:
    """``2 per team``, ``1 per 4 teams, 2 spare``, ``3 m in total``."""
    text = amount(quantity, unit)
    if basis in _PER:
        one, many = _PER[basis]
        text += f" per {one}" if per_n == 1 else f" per {per_n} {many}".rstrip()
    else:
        text += " in total"
    if spare:
        text += f", {plain(spare)} spare"
    return text
