"""Inspection criteria: the check kinds, their evaluation and the battery helpers. The checklists
themselves live in the site library (``inspection/library/rcj-templates.json``)."""

from dataclasses import dataclass
from decimal import Decimal

from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy

NUMBER = "number"
BOOL = "bool"
# One of a few named answers (``Criterion.choices``); some of them pass (``Criterion.passing``).
CHOICE = "choice"
# A battery voltage that can be entered three ways (see ``resolve_battery``). Stored like a
# NUMBER (``value_number`` in volts); the way it was entered goes in ``inputs``.
BATTERY = "battery"
# The kinds that are recorded; a notice is only shown.
RECORDED_KINDS = (NUMBER, BOOL, BATTERY, CHOICE)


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
    # BATTERY only: what a *measured* voltage may reach. "full_charge" (default): the full-charge
    # voltage of the largest allowed nominal pack of the chosen chemistry. "percent": the limit
    # plus a tolerance the inspector types. A typed tolerance overrides "full_charge".
    measured_allowance: str = "full_charge"
    # CHOICE only: ``((value, label), ...)`` and the values that pass.
    choices: tuple = ()
    passing: frozenset = frozenset()

    @classmethod
    def from_row(cls, row) -> Criterion:
        """The criterion of a stored item (``ChecklistItem.as_dict()``, a version's row)."""
        return cls(
            key=row["key"],
            label=row["label"],
            kind=row["kind"],
            unit=row["unit"],
            limit=row["limit"],
            expected=row["expected"],
            rule=row["rule"],
            measured_allowance=row["measured_allowance"],
            choices=tuple(tuple(pair) for pair in row["choices"]),
            passing=frozenset(row["passing"]),
        )

    @property
    def is_numeric(self):
        return self.kind in (NUMBER, BATTERY)

    def values(self, raw):
        """``raw`` as the ``value_number`` / ``value_bool`` pair for this criterion's kind."""
        if self.kind == CHOICE:
            return {"value_number": None, "value_bool": None, "value_choice": raw or ""}
        is_number = self.is_numeric
        return {
            "value_number": raw if is_number else None,
            "value_bool": None if is_number else raw,
            "value_choice": "",
        }

    def evaluate(
        self,
        *,
        value_number=None,
        value_bool=None,
        value_choice="",
        tolerance_pct=None,
        max_allowed=None,
    ):
        """True/False, or None when the value is missing.

        ``max_allowed`` replaces the limit (a measured battery may read above its nominal
        voltage); ``tolerance_pct`` widens it by a percentage.
        """
        if self.kind == CHOICE:
            return value_choice in self.passing if value_choice else None
        if self.kind == BOOL:
            return None if value_bool is None else value_bool == self.expected
        if value_number is None:
            return None
        if self.limit is None:
            return True
        allowed = (
            float(max_allowed)
            if max_allowed is not None
            else self.limit * (1 + float(tolerance_pct or 0) / 100)
        )
        return float(value_number) <= allowed


# Volts per cell: (label, nominal, full charge). The rules limit the *nominal* voltage, but a
# freshly charged pack reads higher, so a measured voltage is compared with the full-charge
# voltage of the largest pack whose nominal voltage is within the limit.
# Full charge: LiPo/Li-ion 4.2 V, LiFePO4 3.65 V, NiMH/NiCd about 1.45 V, alkaline 1.6 V.
CELL_TYPES = {
    "lipo": (gettext_lazy("LiPo / Li-ion (3.7 V per cell)"), Decimal("3.7"), Decimal("4.2")),
    "lifepo4": (gettext_lazy("LiFePO4 (3.2 V per cell)"), Decimal("3.2"), Decimal("3.65")),
    "nimh": (gettext_lazy("NiMH / NiCd (1.2 V per cell)"), Decimal("1.2"), Decimal("1.45")),
    "alkaline": (gettext_lazy("Alkaline (1.5 V per cell)"), Decimal("1.5"), Decimal("1.6")),
}
MAX_BATTERY_CELLS = 12


def full_charge_limit(limit, cell_type):
    """Highest measured voltage of the largest allowed pack of ``cell_type`` (full charge).

    11.1 V nominal limit with LiPo: 3 cells, 12.6 V.
    """
    _label, nominal, full = CELL_TYPES[cell_type]
    cells = int(Decimal(str(limit)) // nominal)
    return full * cells if cells else Decimal(str(limit))


def resolve_battery(
    *,
    nominal=None,
    cell_type="",
    cells=None,
    measured=None,
    tolerance_pct=None,
    limit=None,
    measured_allowance="full_charge",
):
    """The battery voltage from whichever of the three inputs was filled in.

    1. ``cells`` with ``cell_type``: the nominal voltage is computed.
    2. ``nominal``: the nominal voltage typed from the pack's label.
    3. ``measured``: a meter reading. It may reach the full-charge voltage of the allowed
       pack (``cell_type`` gives the chemistry) or, as an alternative, the limit plus
       ``tolerance_pct``. ``measured_allowance="percent"`` makes the tolerance required.

    Returns ``(volts, tolerance_pct, max_allowed, inputs)``, or ``(None, None, None, {})``
    when nothing was entered. Raises ``ValueError`` when the inputs mix methods or are
    incomplete.
    """
    by_cells = cells is not None
    by_nominal = nominal is not None
    by_measured = measured is not None
    if by_cells + by_nominal + by_measured > 1:
        raise ValueError(_("Enter the battery one way only: cells, nominal voltage or measured."))
    if by_cells:
        if not cell_type or tolerance_pct is not None:
            raise ValueError(_("Give the cell type with the number of cells."))
        volts = CELL_TYPES[cell_type][1] * int(cells)
        return volts, None, None, {"mode": "cells", "cell_type": cell_type, "cells": int(cells)}
    if by_nominal:
        if cell_type or tolerance_pct is not None:
            raise ValueError(_("A nominal voltage needs no cell type or tolerance."))
        return nominal, None, None, {"mode": "nominal"}
    if by_measured:
        inputs = {"mode": "measured"}
        if tolerance_pct is not None:
            inputs["tolerance_pct"] = str(tolerance_pct)
            return measured, tolerance_pct, None, inputs
        if measured_allowance == "percent" or limit is None:
            raise ValueError(_("Give the tolerance of the measurement."))
        if not cell_type:
            raise ValueError(
                _("Give the cell type (to know the full-charge voltage) or a tolerance.")
            )
        inputs["cell_type"] = cell_type
        return measured, None, full_charge_limit(limit, cell_type), inputs
    if cell_type or tolerance_pct is not None:
        raise ValueError(_("Give a number of cells or a measured voltage with the cell type."))
    return None, None, None, {}


def describe_battery(inputs, volts):
    """One line for the read-only history, from a stored measurement's ``inputs``."""
    mode = (inputs or {}).get("mode")
    if volts is None:
        return ""
    if mode == "cells":
        name = CELL_TYPES.get(inputs.get("cell_type"), (inputs.get("cell_type"),))[0]
        return _("%(cells)s x %(cell_type)s = %(volts)s V nominal") % {
            "cells": inputs.get("cells"),
            "cell_type": name,
            "volts": volts,
        }
    if mode == "measured":
        if "tolerance_pct" in inputs:
            return _("%(volts)s V measured, tolerance %(tolerance)s") % {
                "volts": volts,
                "tolerance": f"{inputs['tolerance_pct']}%",
            }
        name = CELL_TYPES.get(inputs.get("cell_type"), (inputs.get("cell_type"),))[0]
        return _("%(volts)s V measured, up to full charge of %(cell_type)s") % {
            "volts": volts,
            "cell_type": name,
        }
    return _("%(volts)s V nominal") % {"volts": volts}
