"""Forms for the soccer inspection feature."""

from django import forms

from soccer.inspection_criteria import BOOL, NUMBER, template_for
from soccer.inspection_photos import normalize_robot_photo_upload
from soccer.models import Inspection, LeagueInspectionProfile, Module, RobotPhoto


class LeagueInspectionProfileForm(forms.ModelForm):
    class Meta:
        model = LeagueInspectionProfile
        fields = ["category", "robots_per_team"]

    def __init__(self, *args, league=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.league = league or (self.instance.league if self.instance.pk else None)
        league_type = getattr(self.league, "league_type", None)
        self.allowed_category_choices = (
            LeagueInspectionProfile.category_choices_for_league_type(league_type)
            or LeagueInspectionProfile.Category.choices
        )
        self.fields["category"].choices = self.allowed_category_choices

        default_category = LeagueInspectionProfile.default_category_for_league_type(
            league_type
        )
        default_robots = LeagueInspectionProfile.default_robots_per_team_for_league_type(
            league_type
        )
        if default_category is not None:
            self.initial.setdefault("category", default_category)
            self.fields["category"].initial = default_category
            self.fields["category"].required = False
            self.fields["category"].widget = forms.HiddenInput()
        if default_robots is not None:
            self.initial.setdefault("robots_per_team", default_robots)
            self.fields["robots_per_team"].initial = default_robots
            self.fields["robots_per_team"].required = False
            self.fields["robots_per_team"].widget = forms.HiddenInput()

    def clean_category(self):
        league_type = getattr(self.league, "league_type", None)
        default_category = LeagueInspectionProfile.default_category_for_league_type(
            league_type
        )
        category = default_category or self.cleaned_data["category"]
        allowed_values = {value for value, _label in self.allowed_category_choices}
        if category not in allowed_values:
            raise forms.ValidationError(
                "Inspection category is not available for this league type."
            )
        # Recorded measurements are keyed by the category's criteria
        # template, and both the editable form and the read-only history
        # page resolve that template from the *current* category at
        # render time. Switching it mid-tournament would silently hide
        # every measurement whose key is absent from the new template —
        # the rows (and their audit trail) survive, but the history pages
        # stop showing them. A fresh profile stays fully editable.
        if (
            self.instance.pk
            and category != self.instance.category
            and Inspection.objects.filter(robot__team__league=self.instance.league).exists()
        ):
            raise forms.ValidationError(
                "Category cannot be changed once inspections have been recorded for this league."
            )
        return category

    def clean_robots_per_team(self):
        league_type = getattr(self.league, "league_type", None)
        default_robots = LeagueInspectionProfile.default_robots_per_team_for_league_type(
            league_type
        )
        if default_robots is not None:
            return default_robots
        return self.cleaned_data["robots_per_team"]


class RobotPhotoForm(forms.ModelForm):
    #: Phones produce 3-8 MB photos; anything past this is misuse or a
    #: misconfigured camera, and uploads land on local MEDIA_ROOT disk.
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
            # All criteria are max-limits on physical quantities: a sign
            # typo like -21 must not record a "passing" measurement.
            fields[name] = forms.DecimalField(
                label=label, required=False, min_value=0, max_digits=7, decimal_places=2
            )
        elif crit.kind == BOOL:
            fields[name] = forms.NullBooleanField(label=crit.label, required=False)

    # Blank first choice: without it the <select> preselects "Pass" and an
    # untouched form submit certifies the robot (measurements are all
    # optional, so nothing else would stop it). The field stays required,
    # so the blank option is rejected with a validation error.
    fields["result"] = forms.ChoiceField(choices=[("", "---------"), *Inspection.Result.choices])
    fields["notes"] = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 3}))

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
    """Register a module's identity (MAC/label/type).

    Deliberately has no ``robot`` field: assignment happens on the robot
    inspection page, where the robot is given by the URL — a
    tournament-wide robot dropdown would also offer surplus robots the
    rest of the feature treats as non-existent.
    """

    DUPLICATE_MAC_ERROR = "This MAC is already registered for this tournament."

    class Meta:
        model = Module
        fields = ["mac_address", "label", "module_type"]

    def __init__(self, *args, tournament=None, **kwargs):
        super().__init__(*args, **kwargs)
        # Create views pass the tournament; edit views get it from the
        # instance. Needed for the duplicate-MAC check below, which the
        # Upper("mac_address") functional unique constraint hides from
        # ModelForm.validate_unique.
        self.tournament = tournament or (
            self.instance.tournament if self.instance.tournament_id else None
        )
        # The on-OLED QR scanner (static/js/mac_scanner.js) enhances any
        # input[data-mac-scan]. Marking the field here covers the registry
        # form; the robot inline form carries the attribute in its own
        # template. On the edit page the attribute is inert (no script).
        self.fields["mac_address"].widget.attrs["data-mac-scan"] = True

    def clean_mac_address(self):
        from soccer.inspection import normalize_mac

        mac = normalize_mac(self.cleaned_data["mac_address"])
        if self.tournament is not None:
            duplicates = Module.objects.filter(tournament=self.tournament, mac_address=mac)
            if self.instance.pk:
                duplicates = duplicates.exclude(pk=self.instance.pk)
            if duplicates.exists():
                raise forms.ValidationError(self.DUPLICATE_MAC_ERROR)
        return mac
