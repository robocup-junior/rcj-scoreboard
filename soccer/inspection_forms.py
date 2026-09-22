from django import forms

from soccer.inspection import normalize_mac
from soccer.inspection_criteria import NUMBER, template_for
from soccer.inspection_photos import normalize_robot_photo_upload
from soccer.models import Inspection, LeagueInspectionProfile, Module, RobotPhoto


class LeagueInspectionProfileForm(forms.ModelForm):
    class Meta:
        model = LeagueInspectionProfile
        fields = ["category", "robots_per_team"]

    def clean_category(self):
        category = self.cleaned_data["category"]
        # Measurements are keyed by the category's criteria; switching categories
        # would hide every recorded measurement on the history pages.
        if (
            self.instance.pk
            and "category" in self.changed_data
            and Inspection.objects.filter(robot__team__league=self.instance.league).exists()
        ):
            raise forms.ValidationError(
                "Category cannot be changed once inspections have been recorded for this league."
            )
        return category


class RobotPhotoForm(forms.ModelForm):
    MAX_IMAGE_BYTES = 10 * 1024 * 1024

    class Meta:
        model = RobotPhoto
        fields = ["image", "caption"]

    def clean_image(self):
        image = self.cleaned_data["image"]
        if image.size > self.MAX_IMAGE_BYTES:
            raise forms.ValidationError("Photo is too large (maximum 10 MB).")
        try:
            return normalize_robot_photo_upload(image)
        except (OSError, ValueError) as exc:
            raise forms.ValidationError("Upload a valid image file.") from exc


def build_inspection_form_class(category: str):
    """A Form with one optional ``crit_<key>`` field per criterion plus ``result``/``notes``."""
    fields = {}
    for crit in template_for(category):
        if crit.kind == NUMBER:
            fields[f"crit_{crit.key}"] = forms.DecimalField(
                label=f"{crit.label} ({crit.unit})" if crit.unit else crit.label,
                required=False,
                min_value=0,
                max_digits=7,
                decimal_places=2,
            )
        else:
            fields[f"crit_{crit.key}"] = forms.NullBooleanField(label=crit.label, required=False)

    # Blank first choice so an untouched submit cannot certify the robot.
    fields["result"] = forms.ChoiceField(choices=[("", "---------"), *Inspection.Result.choices])
    fields["notes"] = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 3}))

    def clean(self):
        # PASS alongside a failing measurement is contradictory; CONDITIONAL is the override.
        cleaned = forms.Form.clean(self)
        if cleaned.get("result") != Inspection.Result.PASS:
            return cleaned
        for crit in template_for(category):
            if crit.evaluate(**crit.values(cleaned.get(f"crit_{crit.key}"))) is False:
                raise forms.ValidationError(
                    f"Result 'Pass' contradicts the failing measurement '{crit.label}'. "
                    "Record Fail, or Conditional for an explicit override."
                )
        return cleaned

    fields["clean"] = clean
    return type("InspectionRecordForm", (forms.Form,), fields)


class ModuleForm(forms.ModelForm):
    DUPLICATE_MAC_ERROR = "This MAC is already registered for this tournament."

    class Meta:
        model = Module
        fields = ["mac_address", "label", "module_type"]

    def __init__(self, *args, tournament=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament or (
            self.instance.tournament if self.instance.tournament_id else None
        )
        # Hook for static/js/mac_scanner.js; inert on pages that do not load it.
        self.fields["mac_address"].widget.attrs["data-mac-scan"] = True

    def clean_mac_address(self):
        # The Upper("mac_address") functional unique constraint is invisible to
        # ModelForm.validate_unique, so check duplicates here.
        mac = normalize_mac(self.cleaned_data["mac_address"])
        if self.tournament is not None:
            duplicates = Module.objects.filter(tournament=self.tournament, mac_address=mac)
            if self.instance.pk:
                duplicates = duplicates.exclude(pk=self.instance.pk)
            if duplicates.exists():
                raise forms.ValidationError(self.DUPLICATE_MAC_ERROR)
        return mac
