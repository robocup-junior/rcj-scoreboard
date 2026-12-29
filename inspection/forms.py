from django import forms
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils.translation import gettext as _
from PIL import Image

from core.concurrency import ModelForm
from core.web.widgets import PickList
from inspection.checklists import rulebook_criteria
from inspection.criteria import (
    BATTERY,
    BOOL,
    CELL_TYPES,
    CHOICE,
    MAX_BATTERY_CELLS,
    resolve_battery,
)
from inspection.models import Inspection, Photo
from inspection.photos import make_thumbnail, strip_metadata, validate_original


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
            raise forms.ValidationError(_("Photo has too many pixels.")) from exc
        except (OSError, ValueError, SyntaxError) as exc:
            raise forms.ValidationError(_("Upload a valid image file.")) from exc
        return image


#: A decimal input opens the numeric keyboard with a decimal point on a phone.
_DECIMAL = {"inputmode": "decimal", "autocomplete": "off"}


def _battery_fields(crit):
    """The three ways to enter a battery voltage, as separate optional fields."""
    key = f"crit_{crit.key}"
    return {
        f"{key}_cell_type": forms.ChoiceField(
            label=_("Battery: cell type (chemistry)"),
            required=False,
            choices=[("", "---------"), *((k, label) for k, (label, _n, _f) in CELL_TYPES.items())],
            widget=PickList(single=True, label=_("Battery: cell type (chemistry)")),
            help_text=_(
                "Enter the battery one way only. %(rule)s. By cells the nominal voltage "
                "is computed from the cell type and count. A measured voltage may reach the "
                "full-charge voltage of the allowed pack of that cell type."
            )
            % {"rule": crit.rule},
        ),
        f"{key}_cells": forms.IntegerField(
            label=_("Battery: number of cells"),
            required=False,
            min_value=1,
            max_value=MAX_BATTERY_CELLS,
        ),
        key: forms.DecimalField(
            label=_("Battery: nominal voltage (%(unit)s)") % {"unit": crit.unit},
            required=False,
            min_value=0,
            max_digits=7,
            decimal_places=2,
            widget=forms.NumberInput(attrs=_DECIMAL),
            help_text=_("Typed from the pack's label, not a meter reading."),
        ),
        f"{key}_measured": forms.DecimalField(
            label=_("Battery: measured voltage (%(unit)s)") % {"unit": crit.unit},
            required=False,
            min_value=0,
            max_digits=7,
            decimal_places=2,
            widget=forms.NumberInput(attrs=_DECIMAL),
        ),
        f"{key}_tolerance": forms.DecimalField(
            label=_("Battery: tolerance of the measurement (%), instead of the cell type"),
            required=False,
            min_value=0,
            max_value=50,
            max_digits=5,
            decimal_places=2,
            widget=forms.NumberInput(attrs=_DECIMAL),
            help_text=_(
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


class _Notice:
    """A checklist notice as the recording page lists it (``.label``), never recorded."""

    def __init__(self, label):
        self.label = label


def _tri_state(raw):
    """A posted yes/no answer as True, False or None (unanswered)."""
    if raw in (True, "True", "true", "1"):  # not translated
        return True
    if raw in (False, "False", "false", "0"):  # not translated
        return False
    return None


def build_inspection_form_class(category: str, checklist=None):
    """A Form with one optional ``crit_<key>`` field per criterion plus ``result``/``notes``.

    With ``checklist`` (the ``ChecklistTemplate`` the league's point uses), its active items
    are the criteria, its notices are kept on ``form.notices`` (shown to the inspector, never
    recorded) and its switched-off items on ``form.switched_off``. Without one (an occasion of
    a league with no "before each" point has no point to read it from) the rulebook template
    of ``category`` is read.
    """
    if checklist is not None:
        items = list(checklist.items.all())
        criteria = [c for c in (item.criterion() for item in items if item.active) if c]
        notices = [_Notice(item.label) for item in items if item.active and item.kind == "notice"]
        switched_off = [c for c in (item.criterion() for item in items if not item.active) if c]
    else:
        criteria, notices, switched_off = rulebook_criteria(category), [], []
    fields = {}
    for crit in criteria:
        key = f"crit_{crit.key}"
        if crit.kind == BATTERY:
            fields.update(_battery_fields(crit))
        elif crit.kind == CHOICE:
            fields[key] = forms.ChoiceField(
                label=crit.label,
                required=False,
                choices=[("", "---------"), *crit.choices],
                help_text=crit.rule,
                widget=PickList(
                    single=True,
                    label=crit.label,
                    attrs={"data-passing": ",".join(sorted(crit.passing))},
                ),
            )
        elif crit.kind == BOOL:
            fields[key] = forms.NullBooleanField(
                label=crit.label, required=False, help_text=crit.rule
            )
        else:
            fields[key] = forms.DecimalField(
                label=f"{crit.label} ({crit.unit})" if crit.unit else crit.label,
                required=False,
                min_value=0,
                max_digits=7,
                decimal_places=2,
                help_text=crit.rule,
                widget=forms.NumberInput(
                    attrs={
                        "inputmode": "decimal",
                        "autocomplete": "off",
                        "data-limit": "" if crit.limit is None else f"{crit.limit:g}",
                    }
                ),
            )

    # No pick at first, so an untouched submit cannot certify the robot.
    # The result sits in the page's bottom bar, outside the form element, hence ``form=``.
    fields["result"] = forms.ChoiceField(
        choices=Inspection.Result.choices,
        widget=PickList(
            single=True,
            label=_("Result"),
            start_empty=True,
            attrs={"form": "insp-form", "data-result": ""},
        ),
    )
    fields["conditions"] = forms.CharField(
        label=_("Conditions"),
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=_(
            "One per line. Required for Conditional: what the team must fix or show before "
            "this robot plays. The match's referee ticks each one off before kick-off."
        ),
    )
    fields["notes"] = forms.CharField(
        label=_("Notes (optional)"), required=False, widget=forms.Textarea(attrs={"rows": 3})
    )

    def resolve_batteries(self):
        """Resolve each battery criterion's inputs; a mixed or partial entry is an error."""
        self.batteries = {}
        for crit in criteria:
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
        for crit in criteria:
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
        cleaned = forms.Form.clean(self)
        self.resolve_batteries()
        if cleaned.get("result") == Inspection.Result.CONDITIONAL:
            if not self.condition_lines():
                self.add_error(
                    "conditions",
                    _("A Conditional result needs at least one condition (one per line)."),
                )
            too_long = [c for c in self.condition_lines() if len(c) > CONDITION_MAX_LENGTH]
            if too_long:
                self.add_error(
                    "conditions",
                    _("A condition is at most %(max)s characters.") % {"max": CONDITION_MAX_LENGTH},
                )
        if self.errors or cleaned.get("result") != Inspection.Result.PASS:
            return cleaned
        measured = self.measurement_rows()
        for crit, _values, passed, _inputs in measured:
            if passed is False:
                raise forms.ValidationError(
                    _(
                        "Result 'Pass' contradicts the failing measurement '%(item)s'. "
                        "Record Fail, or Conditional for an explicit override."
                    )
                    % {"item": crit.label}
                )
        # PASS certifies every item, so none may be left without an answer.
        unanswered = [crit.label for crit, _values, passed, _inputs in measured if passed is None]
        if unanswered:
            listed = ", ".join(unanswered[:UNANSWERED_LISTED])
            if len(unanswered) > UNANSWERED_LISTED:
                listed = _("%(items)s and %(count)s more") % {
                    "items": listed,
                    "count": len(unanswered) - UNANSWERED_LISTED,
                }
            raise forms.ValidationError(
                _(
                    "Result 'Pass' needs every item answered. Not answered: %(items)s. "
                    "Record Fail, or Conditional for an explicit override."
                )
                % {"items": listed}
            )
        return cleaned

    fields["notices"] = notices
    fields["switched_off"] = switched_off

    def condition_lines(self):
        """The ``conditions`` text as a list of lines: trimmed, no blanks, no repeats."""
        return parse_condition_lines(self.cleaned_data.get("conditions", ""))

    def rows(self):
        """One entry per criterion for the page: its ``crit``; ``field`` (one input) or ``fields``
        (a battery's inputs); for a yes/no item ``chosen`` ("pass", "fail" or "") and the posted
        ``pass_value`` / ``fail_value``."""
        out = []
        for crit in criteria:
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

    fields["condition_lines"] = condition_lines
    fields["resolve_batteries"] = resolve_batteries
    fields["measurement_rows"] = measurement_rows
    fields["rows"] = rows
    fields["clean"] = clean
    return type("InspectionRecordForm", (forms.Form,), fields)  # not translated
