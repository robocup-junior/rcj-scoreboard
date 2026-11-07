from django import forms
from django.core.files.uploadedfile import SimpleUploadedFile
from PIL import Image

from core.league_catalog import catalog_entry_for
from core.models import Team
from soccer.inspection import normalize_mac
from soccer.inspection_criteria import (
    BATTERY,
    BOOL,
    CELL_TYPES,
    CHOICE,
    MAX_BATTERY_CELLS,
    resolve_battery,
    template_for,
)
from soccer.inspection_custom import checklist_for
from soccer.inspection_photos import (
    ROBOT_PHOTO_MAX_BYTES,
    make_thumbnail,
    strip_metadata,
    validate_original,
)
from soccer.models import (
    Inspection,
    InspectionCustomItem,
    LeagueInspectionProfile,
    Module,
    RobotPhoto,
)

MODE_HELP = (
    "Once per tournament: a robot's latest inspection counts for the rest of the tournament. "
    "Once a day: each match day needs its own inspection. "
    "Before every match: each robot needs a full inspection right before each match "
    "(soccer only, the default); a robot without one shows as blocked until it is inspected. "
    "An open Conditional carries over in every mode until it is cleared or the robot is inspected again. Changing this applies to matches from now on; "
    "past results stay as they are."
)


class LeagueInspectionProfileForm(forms.ModelForm):
    class Meta:
        model = LeagueInspectionProfile
        fields = ["category", "robots_per_team", "mode"]
        widgets = {"mode": forms.RadioSelect}

    def __init__(self, *args, league=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.league = league or (self.instance.league if self.instance.pk else None)
        league_type = getattr(self.league, "league_type", None)
        self.allowed_category_choices = (
            LeagueInspectionProfile.category_choices_for_league_type(league_type)
            or LeagueInspectionProfile.Category.choices
        )
        self.fields["category"].choices = self.allowed_category_choices
        mode_choices = LeagueInspectionProfile.mode_choices_for_league_type(league_type)
        self.fields["mode"].choices = mode_choices or LeagueInspectionProfile.Mode.choices
        self.default_mode = LeagueInspectionProfile.default_mode_for_league_type(league_type)
        self.fields["mode"].initial = self.default_mode
        self.fields["mode"].required = False  # left out: keep the current mode
        self.fields["mode"].label = "Inspection required"
        self.fields["mode"].help_text = MODE_HELP
        self.fields["robots_per_team"].required = False  # see clean_robots_per_team

        default_category = LeagueInspectionProfile.default_category_for_league_type(league_type)
        default_robots = LeagueInspectionProfile.default_robots_per_team_for_league_type(
            league_type
        )
        # A standard league (by its catalog key or name, retired names included) brings its
        # own checklist, pre-selected; the host may still change it (regions adapt the rules).
        entry = catalog_entry_for(self.league) if self.league is not None else None
        if (
            entry is not None
            and not self.instance.pk
            and entry.inspection_category in {v for v, _ in self.allowed_category_choices}
        ):
            self.initial.setdefault("category", entry.inspection_category)
            if entry.robots_per_team:
                self.initial.setdefault("robots_per_team", entry.robots_per_team)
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
        default_category = LeagueInspectionProfile.default_category_for_league_type(league_type)
        category = default_category or self.cleaned_data["category"]
        allowed_values = {value for value, _label in self.allowed_category_choices}
        if category not in allowed_values:
            raise forms.ValidationError(
                "Inspection category is not available for this kind of league."
            )
        # Measurements are keyed by the category's criteria; switching categories
        # would hide every recorded measurement on the history pages.
        if (
            self.instance.pk
            and category != self.instance.category
            and Inspection.objects.filter(robot__team__league=self.instance.league).exists()
        ):
            raise forms.ValidationError(
                "Category cannot be changed once inspections have been recorded for this league."
            )
        return category

    def clean_mode(self):
        mode = self.cleaned_data.get("mode") or (
            self.instance.mode if self.instance.pk else self.default_mode
        )
        if mode not in {value for value, _label in self.fields["mode"].choices}:
            raise forms.ValidationError("This inspection mode is not available for this league.")
        return mode

    def clean_robots_per_team(self):
        league_type = getattr(self.league, "league_type", None)
        default_robots = LeagueInspectionProfile.default_robots_per_team_for_league_type(
            league_type
        )
        if default_robots is not None:
            return default_robots
        robots = self.cleaned_data.get("robots_per_team")
        if robots is None:  # left out: the Entry leagues are 1v1, so one robot per team
            robots = LeagueInspectionProfile.default_robots_per_team_for_category(
                self.cleaned_data.get("category")
            )
        if robots is None:
            raise forms.ValidationError(self.fields["robots_per_team"].error_messages["required"])
        return robots


class InspectionCustomItemForm(forms.Form):
    """Add a check or a notice to the checklist of one league, or of the whole tournament."""

    SCOPE_LEAGUE, SCOPE_TOURNAMENT = "league", "tournament"

    label = forms.CharField(max_length=200)
    kind = forms.ChoiceField(
        choices=InspectionCustomItem.Kind.choices,
        initial=InspectionCustomItem.Kind.CHECK,
        help_text=(
            "A check is answered yes or no and can fail the robot. A notice is only shown to "
            "the inspector, to tell the team; it is never recorded and never blocks a Pass."
        ),
    )
    applies_to = forms.ChoiceField(
        label="Applies to",
        choices=[("category", "This league's checklist"), ("all", "Every checklist")],
        initial="category",
    )
    scope = forms.ChoiceField(
        label="Leagues",
        choices=[
            (SCOPE_LEAGUE, "This league only"),
            (SCOPE_TOURNAMENT, "Every league of the tournament"),
        ],
        initial=SCOPE_LEAGUE,
    )

    def __init__(self, *args, profile=None, can_scope_tournament=False, **kwargs):
        super().__init__(*args, **kwargs)
        self.profile = profile
        if not can_scope_tournament:
            self.fields["scope"].choices = self.fields["scope"].choices[:1]

    def clean_label(self):
        label = " ".join(self.cleaned_data["label"].split())
        if not label:
            raise forms.ValidationError("Enter the text of the item.")
        return label

    @property
    def category(self):
        if self.cleaned_data["applies_to"] == "all" or self.profile is None:
            return ""
        return self.profile.category


class RobotPhotoForm(forms.ModelForm):
    MAX_IMAGE_BYTES = ROBOT_PHOTO_MAX_BYTES

    class Meta:
        model = RobotPhoto
        fields = ["image", "caption", "slot"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["slot"].required = False
        self.thumbnail = None

    def clean_slot(self):
        return self.cleaned_data.get("slot") or RobotPhoto.SLOT_OTHER

    def clean_image(self):
        image = self.cleaned_data["image"]
        if image.size > self.MAX_IMAGE_BYTES:
            raise forms.ValidationError(
                f"Photo is too large (maximum {self.MAX_IMAGE_BYTES // (1024 * 1024)} MB)."
            )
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


def _battery_fields(crit):
    """The three ways to enter a battery voltage, as separate optional fields."""
    key = f"crit_{crit.key}"
    return {
        f"{key}_cell_type": forms.ChoiceField(
            label="Battery: cell type (chemistry)",
            required=False,
            choices=[("", "---------"), *((k, label) for k, (label, _n, _f) in CELL_TYPES.items())],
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
            help_text="Typed from the pack's label, not a meter reading.",
        ),
        f"{key}_measured": forms.DecimalField(
            label=f"Battery: measured voltage ({crit.unit})",
            required=False,
            min_value=0,
            max_digits=7,
            decimal_places=2,
        ),
        f"{key}_tolerance": forms.DecimalField(
            label="Battery: tolerance of the measurement (%), instead of the cell type",
            required=False,
            min_value=0,
            max_value=50,
            max_digits=5,
            decimal_places=2,
            help_text=(
                "Optional alternative to the cell type: the measured voltage may exceed the "
                "limit by this percentage."
            ),
        ),
    }


CONDITION_MAX_LENGTH = 200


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


def build_inspection_form_class(category: str, league=None, checklist=None):
    """A Form with one optional ``crit_<key>`` field per criterion plus ``result``/``notes``.

    With ``league``, the hosts' own checks join the standard ones and their notices are kept
    on ``form.notices`` (shown to the inspector, never recorded). With ``checklist`` (the
    league's ``InspectionChecklist``), its active items are the criteria instead, and the
    rulebook template and custom items are not read.
    """
    if checklist is not None:
        items = checklist.active_items()
        criteria = [c for c in (item.criterion() for item in items) if c is not None]
        notices = [_Notice(item.label) for item in items if item.kind == "notice"]
        switched_off = []
    else:
        criteria, notices, switched_off = (
            checklist_for(league, category, with_switched_off=True)
            if league is not None
            else (template_for(category), [], [])
        )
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
            )

    # Blank first choice so an untouched submit cannot certify the robot.
    fields["result"] = forms.ChoiceField(choices=[("", "---------"), *Inspection.Result.choices])
    fields["conditions"] = forms.CharField(
        label="Conditions",
        required=False,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text=(
            "One per line. Required for Conditional: what the team must fix or show before "
            "this robot plays. The match's referee ticks each one off before kick-off."
        ),
    )
    fields["notes"] = forms.CharField(
        label="Notes (optional)", required=False, widget=forms.Textarea(attrs={"rows": 3})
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
                    "A Conditional result needs at least one condition (one per line).",
                )
            too_long = [c for c in self.condition_lines() if len(c) > CONDITION_MAX_LENGTH]
            if too_long:
                self.add_error(
                    "conditions", f"A condition is at most {CONDITION_MAX_LENGTH} characters."
                )
        if self.errors or cleaned.get("result") != Inspection.Result.PASS:
            return cleaned
        for crit, _values, passed, _inputs in self.measurement_rows():
            if passed is False:
                raise forms.ValidationError(
                    f"Result 'Pass' contradicts the failing measurement '{crit.label}'. "
                    "Record Fail, or Conditional for an explicit override."
                )
        return cleaned

    fields["notices"] = notices
    fields["switched_off"] = switched_off

    def condition_lines(self):
        """The ``conditions`` text as a list of lines: trimmed, no blanks, no repeats."""
        return parse_condition_lines(self.cleaned_data.get("conditions", ""))

    fields["condition_lines"] = condition_lines
    fields["resolve_batteries"] = resolve_batteries
    fields["measurement_rows"] = measurement_rows
    fields["clean"] = clean
    return type("InspectionRecordForm", (forms.Form,), fields)


class _TeamsByLeagueIterator(forms.models.ModelChoiceIterator):
    """Teams as optgroups, one per league."""

    def __iter__(self):
        if self.field.empty_label is not None:
            yield ("", self.field.empty_label)
        groups = {}
        for team in self.queryset:
            groups.setdefault(team.league.name, []).append(self.choice(team))
        yield from groups.items()


class TeamByLeagueField(forms.ModelChoiceField):
    iterator = _TeamsByLeagueIterator


class ModuleForm(forms.ModelForm):
    DUPLICATE_MAC_ERROR = "This MAC is already registered for this tournament."

    class Meta:
        model = Module
        fields = ["mac_address", "team", "label"]
        field_classes = {"team": TeamByLeagueField}

    def __init__(self, *args, tournament=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament or (
            self.instance.tournament if self.instance.tournament_id else None
        )
        # Hook for static/js/mac_scanner.js; inert on pages that do not load it.
        self.fields["mac_address"].widget.attrs["data-mac-scan"] = True
        team = self.fields["team"]
        team.required = False
        team.empty_label = "No team"
        team.label = "Team (optional)"
        teams = Team.objects.select_related("league").order_by("league__name", "name")
        team.queryset = (
            teams.filter(league__tournament=self.tournament) if self.tournament else teams.none()
        )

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
