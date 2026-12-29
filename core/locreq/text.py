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


def _several(name: str) -> str:
    """``Tables`` for ``Table``. A name that is plural already stays, and one that does not
    end in a letter (``PA set (mixer)``) is not bent: it reads ``of PA set (mixer)``."""
    low = name.lower()
    if not low[-1:].isalpha():
        return f"of {name}"
    if low.endswith("s"):
        return name
    if low.endswith(("x", "z", "ch", "sh")):
        return f"{name}es"
    if low.endswith("y") and low[-2:-1] not in "aeiou":
        return f"{name[:-1]}ies"
    return f"{name}s"


def counting(quantity, basis: str, per_n: int, spare, unit: str, of: str = "") -> str:
    """``2 per team``, ``1 per 4 teams, 2 spare``, ``3 m in total``. ``of`` names what a part is
    counted per one of: ``3 per Table``, ``1 per 4 Tables``."""
    text = amount(quantity, unit)
    if basis == "parent" and of:
        text += f" per {of}" if per_n == 1 else f" per {per_n} {_several(of)}"
    elif basis in _PER:
        one, many = _PER[basis]
        text += f" per {one}" if per_n == 1 else f" per {per_n} {many}".rstrip()
    else:
        text += " in total"
    if spare:
        text += f", {plain(spare)} spare"
    return text
