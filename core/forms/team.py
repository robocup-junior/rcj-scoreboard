from django import forms

from core.affiliation import (
    ORGANIZATIONS_HELP,
    OrganizationsField,
    add_regions_fields,
    clean_regions_fields,
)
from core.csv_import import MAX_ROWS
from core.models import Team, TeamContact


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

    # An organization or region edit that makes assigned referees conflict (#382 A4).
    affiliation_rows: tuple | list = ()
    affiliation_retry = False

    def confirmed_matches(self) -> set[int]:
        """Match pks of the ticked confirm box (a comma separated list); empty if unticked."""
        if not self.is_bound:
            return set()
        raws = self.data.getlist("unassign_matches") if hasattr(self.data, "getlist") else []
        return {int(part) for raw in raws for part in raw.split(",") if part.strip().isdigit()}

    def ask_affiliation(self, exc):
        self.affiliation_rows = exc.rows
        self.affiliation_ids = ",".join(str(pk) for pk in sorted({m.pk for m, _r in exc.rows}))
        self.affiliation_retry = bool(self.data.get("unassign_step"))


class TeamContactForm(forms.ModelForm):
    """The contact row. "Schedule emails" records the contact's consent to notifications
    (#184); ticking it needs the second box, which says who agreed (a guardian, for a minor)."""

    notify = forms.BooleanField(required=False, label="Schedule emails")
    notify_consent = forms.BooleanField(
        required=False,
        label="The contact (or their guardian, for a minor) agreed to receive schedule emails",
    )

    class Meta:
        model = TeamContact
        fields = ["kind", "name", "email"]

    def __init__(self, *args, recorded_by=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.recorded_by = recorded_by
        self._had_optin = False
        if self.instance.pk:
            self._had_optin = self._optin_exists(self.instance.email)
            self.initial["notify"] = self._had_optin

    def _optin_exists(self, email) -> bool:
        from core.models import NotificationOptIn

        return NotificationOptIn.objects.filter(
            tournament=self.instance.team.league.tournament_id,
            email__iexact=email or "",
            opted_out_at__isnull=True,
        ).exists()

    def clean(self):
        cleaned = super().clean()
        if self.instance.pk and cleaned.get("email"):
            # Consent belongs to the address being saved, not to the one it replaces.
            self._had_optin = self._optin_exists(cleaned["email"])
        if cleaned.get("notify") and not self._had_optin and not cleaned.get("notify_consent"):
            self.add_error(
                "notify_consent",
                "Tick that the contact agreed before switching schedule emails on.",
            )
        return cleaned

    def save(self, commit=True):
        contact = super().save(commit=commit)
        if commit:
            self.record_notification_choice(contact)
        else:
            # Formsets save with commit=False, then the row, then ``save_m2m``.
            save_m2m = self.save_m2m

            def after_row_saved():
                save_m2m()
                self.record_notification_choice(contact)

            self.save_m2m = after_row_saved
        return contact

    def record_notification_choice(self, contact):
        """Called after the contact row exists; hosts only reach this through the team form."""
        from core.notifications import optin

        if "notify" not in self.changed_data and not (
            self.cleaned_data.get("notify") and not self._had_optin
        ):
            return
        optin.apply_host_choice(
            contact.team.league.tournament,
            contact.email,
            notify=bool(self.cleaned_data.get("notify")),
            recorded_by=self.recorded_by,
            note="Agreed to receive schedule emails (ticked on the team form)",
        )

    def clean_email(self):
        return self.cleaned_data["email"].strip().lower()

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
