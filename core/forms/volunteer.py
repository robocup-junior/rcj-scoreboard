"""Volunteer profile + the two host-configurable setup tables.

``VolunteerForm`` carries proxy fields the model has no column for: ticked experience,
assigned roles (built-in and custom, addressed by token) and an opt-in login account.
The view pins ``tournament`` and calls :meth:`VolunteerForm.sync_related` after save,
inside its transaction; assignments go through ``core.builtin_roles``, which turns a
staff role into a ``StaffGrant``.
"""

from auditlog.models import LogEntry
from django import forms
from django.contrib.auth import get_user_model

from core.audit import created_changes, log_bulk
from core.builtin_roles import (
    BUILTIN_BY_LABEL,
    account_for_email,
    assign_roles,
    assigned_tokens,
    group_options,
    league_label,
    role_options,
)
from core.default_roles import default_role_keys_for
from core.forms.team import PinnedParentUniqueMixin
from core.models import League, Volunteer, VolunteerEvent, VolunteerRole
from core.models_volunteer import next_external_id
from core.roles import ROLES
from core.widgets import PickList


class _TournamentPinnedForm(PinnedParentUniqueMixin, forms.ModelForm):
    """The view pins the tournament, never the browser."""

    pinned_field = "tournament"

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.tournament = tournament


class VolunteerRoleForm(_TournamentPinnedForm):
    """Edit one custom role. New roles go through :class:`VolunteerRoleCreateForm`.

    A custom role that means one of the staff roles can be replaced by it
    (``merge_into``): its holders get the staff role and this role is deleted, applied
    by the view through ``core.builtin_roles.merge_into_builtin``.
    """

    merge_into = forms.ChoiceField(
        label="Replace by built-in role",
        required=False,
        help_text=(
            "If this custom role means one of the built-in roles, replace it: everyone who "
            "holds it gets the staff role instead, with its permissions. This custom role is "
            "then removed."
        ),
    )

    class Meta:
        model = VolunteerRole
        fields = ["league", "name", "position"]

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, tournament=tournament, **kwargs)
        self.fields["merge_into"].choices = [
            ("", "No, keep it a custom role"),
            *((role.key, role.label) for role in ROLES.values()),
        ]
        league_field = self.fields["league"]
        league_field.queryset = tournament.leagues.all()
        league_field.empty_label = "— general role (no league) —"
        league_field.label_from_instance = league_label

    def clean(self):
        cleaned = super().clean()
        # Replacing it deletes the name, so only a kept name must not pose as a built-in.
        if "name" in cleaned and not cleaned.get("merge_into"):
            try:
                _custom_name(cleaned["name"])
            except forms.ValidationError as exc:
                self.add_error("name", exc)
        return cleaned


def _custom_name(name: str) -> str:
    """A custom role may not pose as a built-in one: it would look the same and do nothing."""
    builtin = BUILTIN_BY_LABEL.get(name.strip().lower())
    if builtin is not None:
        raise forms.ValidationError(
            f"{builtin.label!r} is a built-in role, which every tournament "
            "already has: assign that one, so it has its effect."
        )
    return name


class VolunteerRoleCreateForm(forms.Form):
    """One custom role name across any number of leagues: a role per ticked league, or
    one general role. Custom roles only label who does what; the built-in roles (with an
    effect) exist in every tournament already.
    """

    name = forms.CharField(
        max_length=VolunteerRole._meta.get_field("name").max_length,
        help_text="Shown with each league's short name in front, e.g. 'RMZ Judge'.",
    )
    leagues = forms.ModelMultipleChoiceField(
        queryset=League.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        required=False,
        help_text=(
            "One role is created per ticked league. Tick none for a general role "
            "(registration desk, IT, ...), which anyone can be given."
        ),
    )
    position = forms.IntegerField(
        min_value=0,
        initial=0,
        help_text=VolunteerRole._meta.get_field("position").help_text,
    )

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament
        self.fields["leagues"].queryset = tournament.leagues.all()
        self.fields["leagues"].label_from_instance = league_label

    def clean_name(self):
        return _custom_name(self.cleaned_data["name"].strip())

    def clean(self):
        cleaned = super().clean()
        name = cleaned.get("name")
        if not name or "leagues" not in cleaned:
            return cleaned
        # The unique constraints would only catch these one at a time, mid-create.
        same_name = self.tournament.volunteer_roles.filter(name=name)
        leagues = cleaned["leagues"]
        if leagues:
            taken = same_name.filter(league__in=leagues).select_related("league")
            if taken:
                abbrevs = ", ".join(role.league.abbrev for role in taken)
                self.add_error("leagues", f"{name!r} already exists in: {abbrevs}.")
        elif same_name.filter(league__isnull=True).exists():
            self.add_error("name", "There is already a general role with that name.")
        return cleaned

    def save(self) -> list[VolunteerRole]:
        data = self.cleaned_data
        roles = VolunteerRole.objects.bulk_create(
            VolunteerRole(
                tournament=self.tournament,
                league=league,
                name=data["name"],
                position=data["position"],
            )
            for league in (list(data["leagues"]) or [None])
        )
        # bulk_create skips auditlog: one CREATE entry per league's role.
        log_bulk(roles, action=LogEntry.Action.CREATE, changes_for=created_changes)
        return roles


class VolunteerEventForm(_TournamentPinnedForm):
    class Meta:
        model = VolunteerEvent
        fields = ["name", "year"]


class VolunteerForm(_TournamentPinnedForm):
    disciplines = forms.MultipleChoiceField(
        required=False,
        label="Which of Soccer, Rescue and OnStage do they help with?",
        widget=PickList(rows=4),
        help_text=(
            "Soccer, Rescue and OnStage: the volunteer list sorts and filters by them. Most "
            "volunteers help with one."
        ),
    )
    experience = forms.ModelMultipleChoiceField(
        queryset=VolunteerEvent.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        required=False,
        label="RoboCup experience",
        help_text="Tick every past tournament this volunteer worked at.",
    )
    assigned_roles = forms.MultipleChoiceField(
        widget=forms.CheckboxSelectMultiple,
        required=False,
        help_text=(
            "The roles this volunteer actually got, regardless of what they asked for. "
            "Built-in roles take effect: a staff role gives their sign-in account its permissions."
        ),
    )
    link_account = forms.BooleanField(
        required=False,
        label="Give this person a sign-in account",
        help_text=(
            "Links (or creates) the account for the email above, so they can sign in "
            "to this tournament. Once linked, the account stays with this person even "
            "if the email is edited. Leave off to keep them unlinked."
        ),
    )

    class Meta:
        model = Volunteer
        fields = [
            "external_id",
            "first_name",
            "last_name",
            "email",
            "gender",
            "age",
            "country",
            "english_proficiency",
            "notes",
            "preferences",
        ]
        widgets = {
            "notes": forms.Textarea(attrs={"rows": 3}),
            "preferences": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, tournament, actor=None, **kwargs):
        super().__init__(*args, tournament=tournament, **kwargs)
        self.leagues = list(tournament.leagues.all())
        # Evaluated once: assigned_role_groups pairs these with the field's subwidgets.
        self.options = role_options(tournament)
        self.fields["experience"].queryset = tournament.volunteer_events.all()
        self.fields["assigned_roles"].choices = [(o.token, o.label) for o in self.options]
        self.fields["disciplines"].choices = list(League.Type.ordered_choices())
        self.fields["disciplines"].initial = self.instance.discipline_list
        self._shown = set()
        self._unlink = False

        volunteer = self.instance
        if volunteer.pk is not None:
            held = assigned_tokens(tournament, [volunteer])[volunteer.pk]
            # What this form displays as built-in roles: only these can be taken away by it.
            self._shown = held & ROLES.keys()
            initial = {
                "experience": list(volunteer.experience.values_list("pk", flat=True)),
                "assigned_roles": sorted(held),
                "link_account": volunteer.user_id is not None,
            }
            for name, value in initial.items():
                self.fields[name].initial = value
        else:
            # The tournament's default roles come pre-ticked (#413), with the login account
            # they need; the host sees them and can untick any.
            defaults = default_role_keys_for(tournament, actor)
            if defaults:
                self.fields["assigned_roles"].initial = defaults
                self.fields["link_account"].initial = True
                self.fields[
                    "assigned_roles"
                ].help_text += " Pre-ticked: this tournament's default roles (tournament settings)."
            # A suggestion, not a reservation: the host may overwrite or clear it, and the
            # unique constraint still has the last word if two hosts add at once.
            self.fields["external_id"].initial = next_external_id(tournament)
            self.fields["external_id"].help_text = (
                "Suggested: the next free number. Overwrite it with the id from the "
                "system this person came from, or clear it."
            )

    def discipline_warning(self) -> str:
        """Said after saving when more than one discipline is ticked (it still saves)."""
        if len(self.cleaned_data.get("disciplines") or []) > 1:
            return (
                "Saved with more than one of Soccer, Rescue and OnStage. A volunteer rarely helps with more than "
                "one: check that this is right."
            )
        return ""

    def profile_fields(self):
        """The model's own columns, rendered as a plain block above the grouped extras.

        ``preferences`` and ``disciplines`` sit under their own heading instead.
        """
        return [self[name] for name in self._meta.fields if name != "preferences"]

    def assigned_role_groups(self):
        """Role checkboxes grouped: built-in roles, general roles, then each league's."""
        boxes = {
            option.token: box
            for option, box in zip(self.options, self["assigned_roles"].subwidgets, strict=True)
        }
        return [
            {"label": group.label, "boxes": [boxes[o.token] for o in group.options]}
            for group in group_options(self.options, self.leagues)
        ]

    def _taken(self, **lookup) -> bool:
        """Another volunteer in this tournament already holds ``lookup``."""
        return (
            Volunteer.objects.filter(tournament=self.instance.tournament, **lookup)
            .exclude(pk=self.instance.pk or 0)
            .exists()
        )

    def clean(self):
        cleaned = super().clean()

        # Field-level twins of the partial unique constraints, which would otherwise
        # surface as non-field errors.
        email = (cleaned.get("email") or "").strip().lower()
        if email and self._taken(email__iexact=email):
            self.add_error(
                "email", "Another volunteer in this tournament already uses that email address."
            )
        external_id = (cleaned.get("external_id") or "").strip()
        if external_id and self._taken(external_id__iexact=external_id):
            self.add_error(
                "external_id", "Another volunteer in this tournament already has that id."
            )
        self._clean_link_account(cleaned, email)
        return cleaned

    def _clean_link_account(self, cleaned, email: str) -> None:
        staff = [
            option.label
            for option in self.options
            if option.builtin and option.token in (cleaned.get("assigned_roles") or ())
        ]
        if staff and not cleaned.get("link_account"):
            self.add_error(
                "link_account",
                f"{', '.join(staff)} "
                f"{'is a staff role' if len(staff) == 1 else 'are staff roles'}, given to a "
                "sign-in account: keep this ticked, or untick the staff roles.",
            )
        if not cleaned.get("link_account"):
            return
        if not email:
            self.add_error(
                "link_account", "Add an email address first: the account is keyed on it."
            )
        elif self.instance.user_id is None:
            # Only a first link looks the account up by email; a linked volunteer keeps theirs.
            account = get_user_model().objects.filter(email__iexact=email).first()
            if account is not None and self._taken(user=account):
                self.add_error(
                    "link_account",
                    "That account is already linked to another volunteer in this tournament.",
                )

    def save(self, commit=True):
        # Unlinking waits for sync_related: the staff roles shown are revoked from the
        # account still linked, which needs the link to exist until then.
        self.instance.set_disciplines(self.cleaned_data.get("disciplines") or [])
        self._unlink = not self.cleaned_data.get("link_account")
        if not self._unlink and self.instance.user_id is None:
            # Looked up again: the address may have signed up since clean() ran. A linked
            # volunteer keeps their account, so editing the email never strands its grants.
            self.instance.user = account_for_email(self.cleaned_data["email"])
        return super().save(commit=commit)

    def sync_related(self, volunteer, *, granted_by) -> list[str]:
        """Write the proxy fields; called inside the view's transaction.

        Returns the staff role keys newly granted (``core.builtin_roles.assign_roles``).
        """
        data = self.cleaned_data
        volunteer.experience.set(data["experience"])
        newly_granted = assign_roles(
            volunteer, data["assigned_roles"], granted_by=granted_by, shown=self._shown
        )
        if self._unlink and volunteer.user_id is not None:
            volunteer.user = None
            volunteer.save(update_fields=["user"])
        return newly_granted
