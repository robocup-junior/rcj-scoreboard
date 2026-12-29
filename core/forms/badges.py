from django import forms
from django.core.files.base import ContentFile
from django.core.validators import MaxValueValidator, MinValueValidator
from django.utils.translation import gettext_lazy as _

from core.artwork_files import original_ext
from core.badges import kinds as badge_kinds
from core.badges.pdf import Sheet, artwork_png
from core.concurrency import ModelForm
from core.models import BadgeKind, BadgeLayout, CustomBadge
from core.web.widgets import PickList


class BadgeLayoutForm(ModelForm):
    """The badge and paper size: saved on Badge setup, posted with each print (not saved)."""

    class Meta:
        model = BadgeLayout
        fields = [
            "badge_width",
            "badge_height",
            "paper_width",
            "paper_height",
            "margin",
            "one_per_page",
        ]
        labels = {
            "badge_width": _("Width (mm)"),
            "badge_height": _("Height (mm)"),
            "paper_width": _("Paper width (mm)"),
            "paper_height": _("Paper height (mm)"),
            "margin": _("Margin (mm)"),
            "one_per_page": _("One badge per page"),
        }
        help_texts = {"one_per_page": _("Each page is the size of the badge, for label printers.")}

    PAPER = ("paper_width", "paper_height", "margin")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # The model's mm limits, on the form fields: checked before clean() divides by the size,
        # and shown on the inputs.
        for name in self.Meta.fields:
            field = self.fields[name]
            for validator in BadgeLayout._meta.get_field(name).validators:
                if isinstance(validator, MinValueValidator | MaxValueValidator):
                    field.validators.append(validator)
                    key = "min" if isinstance(validator, MinValueValidator) else "max"
                    field.widget.attrs[key] = validator.limit_value
        single = self.fields["one_per_page"].widget.value_from_datadict(
            self.data, self.files, self.add_prefix("one_per_page")
        )
        if self.is_bound and single:
            # The preview leaves out the hidden paper fields, which one badge per page ignores.
            for name in self.PAPER:
                self.fields[name].required = False

    def clean(self):
        cleaned = super().clean()
        for name in self.PAPER:
            if cleaned.get(name) is None and not self.fields[name].required:
                cleaned[name] = getattr(self.instance, name)
        if not self.errors and Sheet.of(cleaned).per_page < 1:
            raise forms.ValidationError(
                _(
                    "The badge does not fit on the paper inside the margin. "
                    "Make it smaller, or print one badge per page."
                )
            )
        return cleaned


class BadgeKindForm(ModelForm):
    """A kind's name, band colour and artwork. The artwork is flattened to a PNG on upload; the
    upload itself is kept beside it. Replacing or removing artwork keeps the old files."""

    artwork_file = forms.FileField(
        label=_("Artwork"),
        required=False,
        help_text=_(
            "PNG, JPEG or a one-page PDF, stretched to cover the badge. "
            "Leave the color blank to print the artwork alone."
        ),
        widget=forms.ClearableFileInput(attrs={"accept": ".png,.jpg,.jpeg,.pdf"}),
    )
    remove_artwork = forms.BooleanField(label=_("Remove the artwork"), required=False)

    class Meta:
        model = BadgeKind
        fields = ["name", "colour"]
        labels = {"name": _("Name")}
        help_texts = {
            "colour": _(
                "The band at the bottom of the badge, like #1f6fb2. "
                "Blank: a grey band, or none when the kind has artwork."
            ),
        }
        widgets = {"colour": forms.TextInput(attrs={"placeholder": "#1f6fb2"})}

    def __init__(self, *args, tournament, **kwargs):
        self.tournament = tournament
        super().__init__(*args, **kwargs)
        if not self.instance.artwork:
            del self.fields["remove_artwork"]

    def token_values(self, obj):
        # The artwork is saved by the same form. Every upload gets a new file name, so the name
        # stands for the picture.
        return {**super().token_values(obj), "artwork": obj.artwork.name}

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        # kinds_of, not the stored rows: an unseeded tournament gets the seed when this saves.
        for kind in badge_kinds.kinds_of(self.tournament):
            if kind.name.lower() == name.lower() and (
                kind.pk is None or kind.pk != self.instance.pk
            ):
                raise forms.ValidationError(_("Another kind already has this name."))
        return name

    def clean_colour(self):
        return self.cleaned_data["colour"].strip().lower()

    def clean_artwork_file(self):
        """``(png, upload bytes)``, or None when nothing was uploaded."""
        upload = self.cleaned_data.get("artwork_file")
        if not upload:
            return None
        data = upload.read()
        try:
            return artwork_png(data), data
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc

    def save(self, commit=True):
        kind = self.instance
        if kind.pk is None:
            kind.tournament = self.tournament
            kind.key = badge_kinds.new_key(self.tournament, kind.name)
            kind.order = badge_kinds.next_order(self.tournament)
        artwork = self.cleaned_data.get("artwork_file")
        if artwork:
            png, data = artwork
            kind.artwork.save("artwork.png", ContentFile(png), save=False)
            kind.artwork_original.save(
                f"original{original_ext(data)}", ContentFile(data), save=False
            )
            kind.artwork_name = self.cleaned_data["artwork_file_name"]
        elif self.cleaned_data.get("remove_artwork"):
            kind.artwork = kind.artwork_original = ""
            kind.artwork_name = ""
        return super().save(commit)

    def clean(self):
        cleaned = super().clean()
        upload = self.files.get(self.add_prefix("artwork_file"))
        cleaned["artwork_file_name"] = upload.name[:200] if upload else ""
        return cleaned


class CustomBadgeForm(ModelForm):
    """An other badge: for someone with no role in the tournament."""

    kind = forms.ChoiceField(label=_("Kind"), widget=PickList(single=True, label=_("Kind")))

    class Meta:
        model = CustomBadge
        fields = ["name", "line1", "line2", "kind"]
        labels = {"name": _("Name")}
        help_texts = {
            "name": _("Leave blank to print a line to write a name on."),
            "line1": _("Under the name, e.g. the organisation."),
            "line2": _("Above the band, e.g. a role or title."),
        }

    def __init__(self, *args, tournament, **kwargs):
        self.tournament = tournament
        super().__init__(*args, **kwargs)
        self.fields["kind"].choices = [
            (kind.key, kind.name) for kind in badge_kinds.kinds_of(tournament)
        ]

    def clean(self):
        cleaned = super().clean()
        if not any(cleaned.get(f, "").strip() for f in ("name", "line1", "line2")):
            raise forms.ValidationError(_("Fill in a name or a line."))
        return cleaned

    def save(self, commit=True):
        self.instance.tournament = self.tournament
        return super().save(commit)
