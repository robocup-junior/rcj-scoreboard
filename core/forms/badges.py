from django import forms

from core.badges import kinds as badge_kinds
from core.badges.pdf import Sheet, artwork_png
from core.models import BadgeKind, BadgeLayout, CustomBadge


class BadgeLayoutForm(forms.ModelForm):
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
            "badge_width": "Width (mm)",
            "badge_height": "Height (mm)",
            "paper_width": "Paper width (mm)",
            "paper_height": "Paper height (mm)",
            "margin": "Margin (mm)",
            "one_per_page": "One badge per page",
        }
        help_texts = {"one_per_page": "Each page is the size of the badge, for label printers."}

    def clean(self):
        cleaned = super().clean()
        if not self.errors and Sheet.of(cleaned).per_page < 1:
            raise forms.ValidationError(
                "The badge does not fit on the paper inside the margin. "
                "Make it smaller, or print one badge per page."
            )
        return cleaned


class BadgeKindForm(forms.ModelForm):
    """A kind's name, band colour and artwork. The artwork is flattened to a PNG on upload."""

    artwork_file = forms.FileField(
        label="Artwork",
        required=False,
        help_text="PNG, JPEG or a one-page PDF, stretched to cover the badge. "
        "Leave the colour blank to print the artwork alone.",
        widget=forms.ClearableFileInput(attrs={"accept": ".png,.jpg,.jpeg,.pdf"}),
    )
    remove_artwork = forms.BooleanField(label="Remove the artwork", required=False)

    class Meta:
        model = BadgeKind
        fields = ["name", "colour"]
        help_texts = {
            "colour": "The band at the bottom of the badge, like #1f6fb2. "
            "Blank: a grey band, or none when the kind has artwork.",
        }
        widgets = {"colour": forms.TextInput(attrs={"placeholder": "#1f6fb2"})}

    def __init__(self, *args, tournament, **kwargs):
        self.tournament = tournament
        super().__init__(*args, **kwargs)
        if not self.instance.artwork:
            del self.fields["remove_artwork"]

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        clash = BadgeKind.objects.filter(tournament=self.tournament, name__iexact=name)
        if clash.exclude(pk=self.instance.pk).exists():
            raise forms.ValidationError("Another kind already has this name.")
        return name

    def clean_colour(self):
        return self.cleaned_data["colour"].strip().lower()

    def clean_artwork_file(self):
        upload = self.cleaned_data.get("artwork_file")
        if not upload:
            return None
        try:
            return artwork_png(upload.read())
        except ValueError as exc:
            raise forms.ValidationError(str(exc)) from exc

    def save(self, commit=True):
        kind = self.instance
        if kind.pk is None:
            kind.tournament = self.tournament
            kind.key = badge_kinds.new_key(self.tournament, kind.name)
            kind.order = badge_kinds.next_order(self.tournament)
        png = self.cleaned_data.get("artwork_file")
        if png:
            kind.artwork = png
            kind.artwork_name = self.cleaned_data["artwork_file_name"]
        elif self.cleaned_data.get("remove_artwork"):
            kind.artwork, kind.artwork_name = b"", ""
        return super().save(commit)

    def clean(self):
        cleaned = super().clean()
        upload = self.files.get(self.add_prefix("artwork_file"))
        cleaned["artwork_file_name"] = upload.name[:200] if upload else ""
        return cleaned


class CustomBadgeForm(forms.ModelForm):
    """An other badge: for someone with no role in the tournament."""

    kind = forms.ChoiceField(label="Kind")

    class Meta:
        model = CustomBadge
        fields = ["name", "line1", "line2", "kind"]
        help_texts = {
            "name": "Leave blank to print a line to write a name on.",
            "line1": "Under the name, e.g. the organisation.",
            "line2": "Above the band, e.g. a job title.",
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
            raise forms.ValidationError("Fill in a name or a line.")
        return cleaned

    def save(self, commit=True):
        self.instance.tournament = self.tournament
        return super().save(commit)
