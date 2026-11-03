from django import forms
from django.utils.timezone import now

from core.affiliation import (
    ORGANIZATIONS_HELP,
    OrganizationsField,
    add_regions_fields,
    clean_regions_fields,
)
from core.csv_import import MAX_ROWS
from core.models import Team, TeamContact, normalize_discord, normalize_phone


class PinnedParentUniqueMixin:
    """Run unique checks with the view-pinned parent FK in scope.

    The parent (``pinned_field``) is set on ``self.instance`` by the view,
    not exposed as a form field (a hidden field would be tamperable), so
    Django's default exclusions would skip the ``(parent, name)``-style
    constraints and let duplicates reach the DB as an IntegrityError.
    """

    pinned_field: str

    def validate_unique(self):
        exclude = self._get_validation_exclusions()
        exclude.discard(self.pinned_field)
        for check in (self.instance.validate_unique, self.instance.validate_constraints):
            try:
                check(exclude=exclude)
            except forms.ValidationError as e:
                self._update_errors(e)


class TeamForm(PinnedParentUniqueMixin, forms.ModelForm):
    pinned_field = "league"
    organizations = OrganizationsField(
        help_text=ORGANIZATIONS_HELP + " Staff only: hosts, committees and scorekeepers see it."
    )

    class Meta:
        model = Team
        fields = [
            "name",
            "country",
            "start_number",
            "seed",
            "organizations",
        ]

    def __init__(self, *args, league=None, **kwargs):
        super().__init__(*args, **kwargs)
        if league is not None:
            self.instance.league = league
        add_regions_fields(self, self.instance.regions or [])

    def clean(self):
        cleaned = super().clean()
        self.instance.regions = clean_regions_fields(self)
        return cleaned


class TeamContactForm(forms.ModelForm):
    """One contact row. Discord/phone need ``consent``, recorded once by ``user`` (#384)."""

    consent = forms.BooleanField(
        required=False,
        label="Consent to store",
        help_text="The contact agreed that staff may store this Discord handle and phone.",
    )

    class Meta:
        model = TeamContact
        fields = ["kind", "name", "email", "discord_handle", "phone", "keep_after_archive"]
        labels = {
            "discord_handle": "Discord handle (optional)",
            "phone": "Phone / WhatsApp (optional)",
            "keep_after_archive": "Keep after the tournament is archived",
        }
        widgets = {
            "phone": forms.TextInput(
                attrs={"type": "tel", "autocomplete": "tel", "inputmode": "tel"}
            ),
            "discord_handle": forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
        }

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["consent"].initial = bool(self.instance.consent_at)

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()

    def clean_discord_handle(self):
        return normalize_discord(self.cleaned_data["discord_handle"], strict=True)

    def clean_phone(self):
        return normalize_phone(self.cleaned_data["phone"], strict=True)

    def _person_changed(self, cleaned):
        # Runs inside clean(), before ModelForm copies cleaned values onto the instance.
        if self.instance.pk is None or "name" not in cleaned or "email" not in cleaned:
            return False
        return cleaned["name"] != self.instance.name or cleaned["email"] != self.instance.email

    def clean(self):
        cleaned = super().clean()
        instance = self.instance
        if self._person_changed(cleaned):
            # Consent and keep-after-archive belonged to the saved person. A different name or
            # email starts again: the ticked box is ignored and both flags are cleared.
            if cleaned.get("discord_handle") or cleaned.get("phone"):
                self.add_error(
                    "consent",
                    "The name or email changed, so this contact's consent was cleared. Save the "
                    "new contact first, then tick consent before adding a Discord handle or phone.",
                )
                return cleaned
            cleaned["consent"] = False
            cleaned["keep_after_archive"] = False
            instance.consent_at = None
            instance.consent_by = None
            instance.consent_source = ""
            return cleaned
        consent = cleaned.get("consent")
        has_values = bool(cleaned.get("discord_handle") or cleaned.get("phone"))
        if consent and not instance.consent_at:
            instance.consent_at = now()
            instance.consent_by = self.user
            instance.consent_source = TeamContact.ConsentSource.REGISTRATION
        elif not consent and instance.consent_at:
            if has_values:
                self.add_error(
                    "consent",
                    "Remove the Discord handle and phone before withdrawing consent.",
                )
            else:
                instance.consent_at = None
                instance.consent_by = None
                instance.consent_source = ""
        if cleaned.get("keep_after_archive") and not consent:
            self.add_error("keep_after_archive", "Keeping needs the contact's consent to store.")
        return cleaned

    def _update_errors(self, errors):
        # The model's consent rule is on ``consent_at``; the form shows it on the checkbox.
        if hasattr(errors, "error_dict") and "consent_at" in errors.error_dict:
            errors = forms.ValidationError(
                {
                    ("consent" if key == "consent_at" else key): value
                    for key, value in errors.error_dict.items()
                }
            )
        super()._update_errors(errors)

    def validate_constraints(self):
        # The formset checks the final addresses after excluding deleted rows.
        # Checking email uniqueness here would reject valid replacements.
        exclude = self._get_validation_exclusions()
        exclude.add("email")
        try:
            self.instance.validate_constraints(exclude=exclude)
        except forms.ValidationError as error:
            self._update_errors(error)


class ContactFormSet(forms.BaseInlineFormSet):
    def clean(self):
        super().clean()
        seen = set()
        for form in self.forms:
            if not form.cleaned_data or form.cleaned_data.get("DELETE"):
                continue
            email = form.cleaned_data.get("email", "")
            if email in seen:
                raise forms.ValidationError("Each contact email may appear only once per team.")
            seen.add(email)

    def save(self, commit=True):
        instances = super().save(commit=False)
        if not commit:
            return instances
        # The view saves the team and contacts in one transaction. Delete all
        # removed contacts first so an earlier row can reuse a later row's email.
        for instance in self.deleted_objects:
            self.delete_existing(instance, commit=True)
        for instance in instances:
            instance.save()
        self.save_m2m()
        return instances

    save.alters_data = True


TeamContactFormSet = forms.inlineformset_factory(
    Team,
    TeamContact,
    form=TeamContactForm,
    formset=ContactFormSet,
    extra=1,
    max_num=100,
    validate_max=True,
    can_delete=True,
)


class CsvUploadForm(forms.Form):
    """Validates the upload only; the row cap is enforced by ``core.csv_import.read_csv``."""

    csv_file = forms.FileField(
        label="CSV file",
        help_text=(
            f"UTF-8 CSV with a header row. Max 1 MB, {MAX_ROWS} lines "
            "(a team with several contacts takes one line per contact)."
        ),
    )

    def clean_csv_file(self):
        f = self.cleaned_data["csv_file"]
        if f.size > 1024 * 1024:
            raise forms.ValidationError(
                "File too large (max 1 MB). Got %(size)s bytes.",
                params={"size": f.size},
            )
        return f
