from django import forms
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from core.concurrency import ModelForm
from core.text import listed
from core.web.widgets import PickOne
from inspection.checklists import rulebook_criteria
from inspection.criteria import (
    BATTERY,
    BOOL,
    CELL_TYPES,
    CHOICE,
    MAX_BATTERY_CELLS,
    resolve_battery,
)
from inspection.models import ChecklistItem, Inspection, Photo
from inspection.photos import make_thumbnail, strip_metadata, validate_original


def form_error_text(form) -> str:
    """Every error of ``form`` in one line."""
    return "; ".join(e for errors in form.errors.values() for e in errors)


class PhotoForm(ModelForm):
    class Meta:
        model = Photo
        fields = ["image", "slot"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["slot"].required = False
        self.thumbnail = None

    def clean_slot(self):
        return self.cleaned_data.get("slot") or Photo.SLOT_OTHER

    def clean_image(self):
        image = self.cleaned_data["image"]
        validate_original(image)
        try:
            # GPS, camera and owner metadata are dropped before anything is stored; the
            # pixels are untouched. The thumbnail is made from the stripped bytes too.
            image.seek(0)
            image = SimpleUploadedFile(
                image.name, strip_metadata(image.read()), content_type=image.content_type
            )
            self.thumbnail = make_thumbnail(image)
        except Image.DecompressionBombError as exc:
            raise forms.ValidationError("Photo has too many pixels.") from exc
        except (OSError, ValueError, SyntaxError) as exc:
            raise forms.ValidationError("Upload a valid image file.") from exc
        return image


#: A decimal input opens the numeric keyboard with a decimal point on a phone.
_DECIMAL = {"inputmode": "decimal", "autocomplete": "off"}


def _battery_fields(crit):
    """The three ways to enter a battery voltage, as separate optional fields."""
    key = f"crit_{crit.key}"
    return {
        f"{key}_cell_type": forms.ChoiceField(
            label="Battery: cell type (chemistry)",
            required=False,
            choices=[("", "---------"), *((k, label) for k, (label, _n, _f) in CELL_TYPES.items())],
            widget=PickOne("Battery: cell type (chemistry)"),
            help_text=(
                f"Enter the battery one way only. {crit.rule}. By cells the nominal voltage "
                "is computed from the cell type and count. A measured voltage may reach the "
                "full-charge voltage of the allowed pack of that cell type."
            ),
        ),
        f"{key}_cells": forms.IntegerField(
            label="Battery: number of cells",
            required=False,
            min_value=1,
            max_value=MAX_BATTERY_CELLS,
        ),
        key: forms.DecimalField(
            label=f"Battery: nominal voltage ({crit.unit})",
            required=False,
            min_value=0,
            max_digits=7,
            decimal_places=2,
            widget=forms.NumberInput(attrs=_DECIMAL),
            help_text="Typed from the pack's label, not a meter reading.",
        ),
        f"{key}_measured": forms.DecimalField(
            label=f"Battery: measured voltage ({crit.unit})",
            required=False,
            min_value=0,
            max_digits=7,
            decimal_places=2,
            widget=forms.NumberInput(attrs=_DECIMAL),
        ),
        f"{key}_tolerance": forms.DecimalField(
            label="Battery: tolerance of the measurement (%), instead of the cell type",
            required=False,
            min_value=0,
            max_value=50,
            max_digits=5,
            decimal_places=2,
            widget=forms.NumberInput(attrs=_DECIMAL),
            help_text=(
                "Optional alternative to the cell type: the measured voltage may exceed the "
                "limit by this percentage."
            ),
        ),
    }


CONDITION_MAX_LENGTH = 200
#: How many unanswered items the "Pass needs every item answered" error names.
UNANSWERED_LISTED = 5


def parse_condition_lines(text: str) -> list[str]:
    """One condition per non-blank line, trimmed, in order, repeats dropped."""
    seen, lines = set(), []
    for raw in (text or "").splitlines():
        line = " ".join(raw.split())
        if line and line.casefold() not in seen:
            seen.add(line.casefold())
            lines.append(line)
    return lines


def _tri_state(raw):
    """A posted yes/no answer as True, False or None (unanswered)."""
    if raw in (True, "True", "true", "1"):
        return True
    if raw in (False, "False", "false", "0"):
        return False
    return None


def _criterion_fields(crit) -> dict:
    """The ``crit_<key>`` input of one checklist item (a battery has several), all optional."""
    key = f"crit_{crit.key}"
    if crit.kind == BATTERY:
        return _battery_fields(crit)
    if crit.kind == CHOICE:
        field = forms.ChoiceField(
            label=crit.label,
            required=False,
            choices=[("", "---------"), *crit.choices],
            help_text=crit.rule,
            widget=PickOne(crit.label, attrs={"data-passing": ",".join(sorted(crit.passing))}),
        )
    elif crit.kind == BOOL:
        field = forms.NullBooleanField(label=crit.label, required=False, help_text=crit.rule)
    else:
        field = forms.DecimalField(
            label=f"{crit.label} ({crit.unit})" if crit.unit else crit.label,
            required=False,
            min_value=0,
            max_digits=7,
            decimal_places=2,
            help_text=crit.rule,
            widget=forms.NumberInput(
                attrs={**_DECIMAL, "data-limit": "" if crit.limit is None else f"{crit.limit:g}"}
            ),
        )
    return {key: field}


class InspectionForm(forms.Form):
    """One inspection: an input per active item of ``checklist`` (the one the inspection point
    uses), then the result, the conditions and the notes. ``notices`` are the checklist's items
    shown to the inspector and never recorded, ``switched_off`` its checks that are not asked.
    Without a checklist (an occasion of a league with no "before each" point has no point to read
    it from) the rulebook template of ``category`` is read."""

    # No pick at first, so an untouched submit cannot certify the robot.
    # The result sits in the page's bottom bar, outside the form element, hence ``form=``.
    result = forms.ChoiceField(
        choices=Inspection.Result.choices,
        widget=PickOne("Result", start_empty=True, attrs={"form": "insp-form", "data-result": ""}),
    )
    conditions = forms.CharField(
        label="Conditions",
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=(
            "One per line. Required for Conditional: what the team must fix or show before "
            "this robot plays. The match's referee ticks each one off before kick-off."
        ),
    )
    notes = forms.CharField(
        label="Notes (optional)", required=False, widget=forms.Textarea(attrs={"rows": 3})
    )

    def __init__(self, data=None, *, checklist=None, category=""):
        super().__init__(data)
        if checklist is None:
            self.criteria, self.notices, self.switched_off = rulebook_criteria(category), [], []
        else:
            active, off = [], []
            for item in checklist.items.all():
                (active if item.active else off).append(item)
            self.criteria = [c for c in (item.criterion() for item in active) if c]
            self.notices = [item for item in active if item.kind == ChecklistItem.Kind.NOTICE]
            self.switched_off = [c for c in (item.criterion() for item in off) if c]
        inputs = {}
        for crit in self.criteria:
            inputs |= _criterion_fields(crit)
        self.fields = {**inputs, **self.fields}  # the items first, on the page and in errors

    def condition_lines(self):
        """The ``conditions`` text as a list of lines: trimmed, no blanks, no repeats."""
        return parse_condition_lines(self.cleaned_data.get("conditions", ""))

    def rows(self):
        """One entry per criterion for the page: its ``crit``; ``field`` (one input) or ``fields``
        (a battery's inputs); for a yes/no item ``chosen`` ("pass", "fail" or "") and the posted
        ``pass_value`` / ``fail_value``."""
        out = []
        for crit in self.criteria:
            key = f"crit_{crit.key}"
            if crit.kind == BATTERY:
                suffixes = ("_cell_type", "_cells", "", "_measured", "_tolerance")
                out.append({"crit": crit, "fields": [self[key + s] for s in suffixes]})
            elif crit.kind == BOOL:
                answer = _tri_state(self[key].value())
                out.append(
                    {
                        "crit": crit,
                        "field": self[key],
                        "pass_value": "true" if crit.expected else "false",
                        "fail_value": "false" if crit.expected else "true",
                        "chosen": ""
                        if answer is None
                        else "pass"
                        if answer == crit.expected
                        else "fail",
                    }
                )
            else:
                out.append({"crit": crit, "field": self[key]})
        return out

    def _resolve_batteries(self):
        """Resolve each battery criterion's inputs; a mixed or partial entry is an error."""
        self.batteries = {}
        for crit in self.criteria:
            if crit.kind != BATTERY:
                continue
            key = f"crit_{crit.key}"
            data = self.cleaned_data
            try:
                self.batteries[crit.key] = resolve_battery(
                    nominal=data.get(key),
                    cell_type=data.get(f"{key}_cell_type") or "",
                    cells=data.get(f"{key}_cells"),
                    measured=data.get(f"{key}_measured"),
                    tolerance_pct=data.get(f"{key}_tolerance"),
                    limit=crit.limit,
                    measured_allowance=crit.measured_allowance,
                )
            except ValueError as exc:
                self.add_error(key, str(exc))

    def measurement_rows(self):
        """``(criterion, values, passed, inputs)`` per criterion of the validated form."""
        rows = []
        for crit in self.criteria:
            tolerance, max_allowed, inputs = None, None, {}
            if crit.kind == BATTERY:
                raw, tolerance, max_allowed, inputs = self.batteries.get(
                    crit.key, (None, None, None, {})
                )
            else:
                raw = self.cleaned_data.get(f"crit_{crit.key}")
            values = crit.values(raw)
            rows.append(
                (
                    crit,
                    values,
                    crit.evaluate(**values, tolerance_pct=tolerance, max_allowed=max_allowed),
                    inputs,
                )
            )
        return rows

    def clean(self):
        # PASS alongside a failing measurement is contradictory; CONDITIONAL is the override.
        cleaned = super().clean()
        self._resolve_batteries()
        if cleaned.get("result") == Inspection.Result.CONDITIONAL:
            if not self.condition_lines():
                self.add_error(
                    "conditions",
                    "A Conditional result needs at least one condition (one per line).",
                )
            too_long = [c for c in self.condition_lines() if len(c) > CONDITION_MAX_LENGTH]
            if too_long:
                self.add_error(
                    "conditions", f"A condition is at most {CONDITION_MAX_LENGTH} characters."
                )
        if self.errors or cleaned.get("result") != Inspection.Result.PASS:
            return cleaned
        measured = self.measurement_rows()
        for crit, _values, passed, _inputs in measured:
            if passed is False:
                raise forms.ValidationError(
                    f"Result 'Pass' contradicts the failing measurement '{crit.label}'. "
                    "Record Fail, or Conditional for an explicit override."
                )
        # PASS certifies every item, so none may be left without an answer.
        unanswered = [crit.label for crit, _values, passed, _inputs in measured if passed is None]
        if unanswered:
            raise forms.ValidationError(
                "Result 'Pass' needs every item answered. Not answered: "
                f"{listed(unanswered, UNANSWERED_LISTED)}. "
                "Record Fail, or Conditional for an explicit override."
            )
        return cleaned
