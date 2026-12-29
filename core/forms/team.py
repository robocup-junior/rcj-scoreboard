from django import forms
from django.db.models import Exists, OuterRef
from django.utils.text import format_lazy
from django.utils.timezone import now
from django.utils.translation import gettext_lazy as _

from core.affiliation import (
    OrganizationsField,
    add_regions_fields,
    clean_regions_fields,
)
from core.concurrency import ModelForm
from core.csv_io import MAX_ROWS, validate_upload_size
from core.ids import parse_pk
from core.models import (
    ContactKind,
    NotificationOptIn,
    Team,
    TeamContact,
    normalize_discord,
    normalize_phone,
)
from core.notifications import optin
from core.teams import contact_kinds
from core.web.widgets import PickList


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


class TeamForm(PinnedParentUniqueMixin, ModelForm):
    pinned_field = "league"
    organizations = OrganizationsField(
        help_text=_(
            "Schools or clubs, separated by semicolons. Matching ignores case and extra spaces. "
            "Staff only: organizers, committees and referees see it."
        )
    )

    class Meta:
        model = Team
        fields = [
            "name",
            "start_number",
            "seed",
            "organizations",
        ]
        labels = {"name": _("Name"), "start_number": _("Start number"), "seed": _("Seed")}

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
        return {pk for raw in raws for part in raw.split(",") if (pk := parse_pk(part)) is not None}

    def ask_affiliation(self, exc):
        self.affiliation_rows = exc.rows
        self.affiliation_ids = ",".join(str(pk) for pk in sorted({m.pk for m, _r in exc.rows}))
        self.affiliation_retry = bool(self.data.get("unassign_step"))


#: Name of the button that confirms a person change that clears the old person's contact
#: details (TM-02); the form prefix goes in front.
CONFIRM_CLEAR_OLD = "confirm_clear_old"


class TeamContactForm(forms.ModelForm):
    """One contact row. Discord/phone need ``consent``, recorded once by ``user`` (#384).

    "Schedule emails" records the contact's consent to notifications (#184); ticking it needs
    the second box, which says who agreed (a guardian, for a minor)."""

    consent = forms.BooleanField(
        required=False,
        label=_("Consent to store"),
        help_text=_("The contact agreed that staff may store this Discord handle and phone."),
    )
    notify = forms.BooleanField(required=False, label=_("Schedule emails"))
    notify_consent = forms.BooleanField(
        required=False,
        label=_("The contact (or their guardian, for a minor) agreed to receive schedule emails"),
    )

    class Meta:
        model = TeamContact
        fields = ["kind", "name", "email", "discord_handle", "phone", "keep_after_archive"]
        labels = {
            "name": _("Name"),
            "email": _("Email"),
            "discord_handle": _("Discord handle (optional)"),
            "phone": _("Phone / WhatsApp (optional)"),
            "keep_after_archive": _("Keep after the tournament is archived"),
        }
        widgets = {
            "phone": forms.TextInput(
                attrs={"type": "tel", "autocomplete": "tel", "inputmode": "tel"}
            ),
            "discord_handle": forms.TextInput(attrs={"autocomplete": "off", "spellcheck": "false"}),
        }

    def __init__(self, *args, user=None, recorded_by=None, tournament=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.fields["kind"] = forms.ChoiceField(
            label=_("Role"),
            choices=self._kind_choices(tournament),
            initial=TeamContact.Kind.MEMBER,
            widget=PickList(single=True, label=_("Role"), submit=False),
        )
        self.needs_clear_confirmation = False
        self.fields["consent"].initial = bool(self.instance.consent_at)
        self.recorded_by = recorded_by
        self._had_optin = False
        if recorded_by is None:
            # No host to attribute a choice to (the admin inline): the fields are not rendered,
            # so an absent post must not read as "switched off".
            del self.fields["notify"], self.fields["notify_consent"]
        if self.instance.pk:
            self._had_optin = optin.has_active_optin(
                self.instance.team.league.tournament_id, self.instance.email
            )
            if "notify" in self.fields:
                self.initial["notify"] = self._had_optin

    def _kind_choices(self, tournament):
        """The kinds of the team's tournament (TP-12 b). Without one (a new team in the admin)
        every kind any tournament has, the two built-in ones first."""
        if tournament is None and self.instance.team_id:
            tournament = self.instance.team.league.tournament
        if tournament is not None:
            return [(k.key, k.name) for k in contact_kinds.kinds_of(tournament)]
        seen = {s.key: s.name for s in contact_kinds.SEED}
        for key, name in ContactKind.objects.order_by("order", "id").values_list("key", "name"):
            seen.setdefault(key, name)
        return list(seen.items())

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
        if "notify" not in self.changed_data and not (
            self.cleaned_data.get("notify") and not self._had_optin
        ):
            return
        optin.apply_host_choice(
            contact.team.league.tournament,
            contact.email,
            notify=bool(self.cleaned_data.get("notify")),
            recorded_by=self.recorded_by,
            note="Agreed to receive schedule emails (ticked on the team form)",  # not translated
        )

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
            # Consent and keep-after-archive belonged to the saved person; none of it carries
            # over. What the host ticks in this same save is recorded below as the new
            # person's own consent (who, when, source), including a Discord handle or phone.
            instance.consent_at = None
            instance.consent_by = None
            instance.consent_source = ""
            instance.keep_after_archive = False
        if instance.pk and cleaned.get("email"):
            # Consent belongs to the address being saved, not to the one it replaces.
            self._had_optin = optin.has_active_optin(
                instance.team.league.tournament_id, cleaned["email"]
            )
        consent = cleaned.get("consent")
        has_values = bool(cleaned.get("discord_handle") or cleaned.get("phone"))
        if self._person_changed(cleaned) and has_values and not consent:
            # TM-02: a new person on a row that still carries a Discord handle or phone. A red
            # confirmation first; its button posts ``<prefix>-confirm_clear_old``, and the save
            # then goes through with the consent cleared and the old person's handle and phone
            # gone with it (stored contact details always need consent, so they cannot stay).
            if self.data.get(self.add_prefix(CONFIRM_CLEAR_OLD)):
                cleaned["discord_handle"] = ""
                cleaned["phone"] = ""
                has_values = False
            else:
                self.needs_clear_confirmation = True
                self.add_error(
                    "consent",
                    _(
                        "This row has a new person. Saving clears the consent given for the old "
                        "person, and their Discord handle and phone with it."
                    ),
                )
        if consent and not instance.consent_at:
            instance.consent_at = now()
            instance.consent_by = self.user
            instance.consent_source = TeamContact.ConsentSource.REGISTRATION
        elif not consent and instance.consent_at:
            if has_values:
                self.add_error(
                    "consent",
                    _("Remove the Discord handle and phone before withdrawing consent."),
                )
            else:
                instance.consent_at = None
                instance.consent_by = None
                instance.consent_source = ""
        if cleaned.get("keep_after_archive") and not consent:
            self.add_error("keep_after_archive", _("Keeping needs the contact's consent to store."))
        if cleaned.get("notify") and not self._had_optin and not cleaned.get("notify_consent"):
            self.add_error(
                "notify_consent",
                _("Tick that the contact agreed before switching schedule emails on."),
            )
        return cleaned

    def full_clean(self):
        super().full_clean()
        # The row template prints these errors in ``<id>_errors`` spans: tie them to the boxes.
        for name in ("consent", "keep_after_archive"):
            if name in self._errors:
                self.fields[name].widget.attrs["aria-describedby"] = (
                    f"{self[name].id_for_label}_errors"
                )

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


def check_unique_contact_emails(formset) -> None:
    """Refuse the same email on two kept rows; shared by the team form and the admin inline."""
    seen = set()
    for form in formset.forms:
        if not form.cleaned_data or form.cleaned_data.get("DELETE"):
            continue
        email = form.cleaned_data.get("email", "")
        if email in seen:
            raise forms.ValidationError(_("Each contact email may appear only once per team."))
        seen.add(email)


class ContactFormSet(forms.BaseInlineFormSet):
    def clean(self):
        super().clean()
        check_unique_contact_emails(self)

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


class TeamEditForm(TeamForm):
    token_required = True

    def token_values(self, obj):
        # The contact formset and the team are saved together. A stale checkbox
        # can otherwise undo a contact's change to their schedule emails.
        active = NotificationOptIn.objects.filter(
            tournament_id=self.instance.league.tournament_id,
            email__iexact=OuterRef("email"),
            opted_out_at__isnull=True,
        )
        contacts = list(obj.contacts.order_by("pk").annotate(notify=Exists(active)))
        fields = ("pk", *TeamContactForm.Meta.fields, "consent_at")
        return {
            **super().token_values(obj),
            "regions": obj.regions,
            "contacts": [[getattr(row, field) for field in fields] for row in contacts],
            "schedule_emails": [row.pk for row in contacts if row.notify],
        }

    def last_edit(self, obj, changed):
        if "contacts" not in changed:
            return super().last_edit(obj, changed)

        from auditlog.models import LogEntry
        from django.contrib.contenttypes.models import ContentType

        from core.activity.page import involves_q

        return (
            LogEntry.objects.filter(
                involves_q("team_ids", obj.pk),
                content_type=ContentType.objects.get_for_model(TeamContact),
            )
            .select_related("actor")
            .first()
        )


class CsvUploadForm(forms.Form):
    """Validates the upload only; the row cap is enforced by ``core.csv_io.read_csv``."""

    csv_file = forms.FileField(
        label=_("CSV file"),
        help_text=format_lazy(
            _(
                "UTF-8 CSV with a header row. Max 1 MB, {lines} lines "
                "(a team with several contacts takes one line per contact)."
            ),
            lines=MAX_ROWS,
        ),
    )

    def clean_csv_file(self):
        return validate_upload_size(self.cleaned_data["csv_file"])


class TeamWithdrawForm(forms.Form):
    """Withdrawing a team from the whole tournament is confirmed by typing its code (TM-030).

    Teams have no code of their own yet, so the code is the team's name (unique in its league).
    """

    team_code = forms.CharField(label=_("Team code"))

    def __init__(self, *args, team, **kwargs):
        super().__init__(*args, **kwargs)
        self.team = team

    def clean_team_code(self):
        typed = self.cleaned_data["team_code"]
        if typed != self.team.name:
            raise forms.ValidationError(
                _("Type '%(value)s' exactly to confirm.") % {"value": self.team.name}
            )
        return typed
