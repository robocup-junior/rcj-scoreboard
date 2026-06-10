"""Forms for the soccer inspection feature."""

from django import forms

from soccer.inspection_criteria import BOOL, NUMBER, template_for
from soccer.models import Inspection, LeagueInspectionProfile, Module, RobotPhoto


class LeagueInspectionProfileForm(forms.ModelForm):
    class Meta:
        model = LeagueInspectionProfile
        fields = ["category", "robots_per_team"]


class RobotPhotoForm(forms.ModelForm):
    class Meta:
        model = RobotPhoto
        fields = ["image", "caption"]


def build_inspection_form_class(category: str):
    """Build a Form class with one field per criterion for ``category``.

    Numeric criteria -> optional DecimalField named ``crit_<key>``.
    Bool criteria    -> optional NullBooleanField named ``crit_<key>``.
    Plus an overall ``result`` ChoiceField and a ``notes`` field.
    """
    fields = {}
    for crit in template_for(category):
        name = f"crit_{crit.key}"
        if crit.kind == NUMBER:
            label = f"{crit.label} ({crit.unit})" if crit.unit else crit.label
            fields[name] = forms.DecimalField(
                label=label, required=False, max_digits=7, decimal_places=2
            )
        elif crit.kind == BOOL:
            fields[name] = forms.NullBooleanField(label=crit.label, required=False)

    fields["result"] = forms.ChoiceField(choices=Inspection.Result.choices)
    fields["notes"] = forms.CharField(required=False, widget=forms.Textarea)

    def clean(self):
        # The overall result is the inspector's judgment and measurements
        # stay optional (None = not measured), but PASS alongside a
        # measurement that evaluates as failing is contradictory data —
        # the dashboard would show the robot cleared while its own record
        # says otherwise. CONDITIONAL is the explicit override path.
        cleaned = forms.Form.clean(self)
        if cleaned.get("result") != Inspection.Result.PASS:
            return cleaned
        for crit in template_for(category):
            raw = cleaned.get(f"crit_{crit.key}")
            value_number = raw if crit.kind == NUMBER else None
            value_bool = raw if crit.kind == BOOL else None
            if crit.evaluate(value_number=value_number, value_bool=value_bool) is False:
                raise forms.ValidationError(
                    f"Result 'Pass' contradicts the failing measurement "
                    f"'{crit.label}'. Record Fail, or Conditional for an "
                    f"explicit override."
                )
        return cleaned

    fields["clean"] = clean

    return type("InspectionRecordForm", (forms.Form,), fields)


class ModuleForm(forms.ModelForm):
    class Meta:
        model = Module
        fields = ["mac_address", "label", "module_type", "robot"]

    def clean_mac_address(self):
        from soccer.inspection import normalize_mac

        return normalize_mac(self.cleaned_data["mac_address"])
