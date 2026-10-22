"""Volunteer profile + the two host-configurable setup tables.

``VolunteerForm`` carries proxy fields the model has no column for: ticked experience,
assigned roles (built-in and custom, addressed by token) and an opt-in login account.
The view pins ``tournament`` and calls :meth:`VolunteerForm.sync_related` after save,
inside its transaction; assignments go through ``core.builtin_roles`` for the built-in
roles' effects.
"""

from django import forms
from django.contrib.auth import get_user_model

from core.builtin_roles import (
    BUILTIN_GROUP,
    assign_roles,
    assigned_tokens,
    role_options,
    sync_referee,
)
from core.forms.team import PinnedParentUniqueMixin
from core.models import League, Volunteer, VolunteerEvent, VolunteerRole
from core.models_volunteer import next_external_id
from core.roles import BUILTIN_VOLUNTEER_ROLES, ROLES

BUILTIN_GROUP_LABEL = "Built-in roles"


def league_label(league) -> str:
    """``League.__str__`` appends the tournament, which is noise inside one tournament."""
    return f"{league.abbrev} · {league.name}"


class _TournamentPinnedForm(PinnedParentUniqueMixin, forms.ModelForm):
    """The view pins the tournament, never the browser."""

    pinned_field = "tournament"

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.instance.tournament = tournament


class VolunteerRoleForm(_TournamentPinnedForm):
    """Edit one custom role. New roles go through :class:`VolunteerRoleCreateForm`.

    A custom role that means one of the app's own roles can be replaced by it
    (``merge_into``): its holders get the built-in role and this role is deleted, applied
    by the view through ``core.builtin_roles.merge_into_builtin``.
    """

    merge_into = forms.ChoiceField(
        label="Replace by built-in role",
        required=False,
        help_text=(
            "If this custom role means one of the built-in roles, replace it: everyone who "
            "holds it gets the built-in role instead, with its effect (staff access, or the "
            "referee roster). This custom role is then removed."
        ),
    )

    class Meta:
        model = VolunteerRole
        fields = ["league", "name", "position"]

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, tournament=tournament, **kwargs)
        self.fields["merge_into"].choices = [
            ("", "No, keep it a custom role"),
            *((role.key, role.label) for role in BUILTIN_VOLUNTEER_ROLES.values()),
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
    taken = {role.label.lower(): role.label for role in BUILTIN_VOLUNTEER_ROLES.values()}
    if name and name.strip().lower() in taken:
        raise forms.ValidationError(
            f"{taken[name.strip().lower()]!r} is a built-in role, which every tournament "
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
        return VolunteerRole.objects.bulk_create(
            VolunteerRole(
                tournament=self.tournament,
                league=league,
                name=data["name"],
                position=data["position"],
            )
            for league in (list(data["leagues"]) or [None])
        )


class VolunteerEventForm(_TournamentPinnedForm):
    class Meta:
        model = VolunteerEvent
        fields = ["name", "year"]


class VolunteerForm(_TournamentPinnedForm):
    experience = forms.ModelMultipleChoiceField(
        queryset=VolunteerEvent.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        required=False,
        label="RoboCup experience",
        help_text="Tick every past event this volunteer worked at.",
    )
    assigned_roles = forms.MultipleChoiceField(
        widget=forms.CheckboxSelectMultiple,
        required=False,
        help_text=(
            "The roles this volunteer actually got, regardless of what they asked for. "
            "Built-in roles take effect: staff roles give their login account access, "
            "Referee puts them on the referee roster."
        ),
    )
    link_account = forms.BooleanField(
        required=False,
        label="Give this person a login account",
        help_text=(
            "Links (or creates) the account for the email above, so they can sign in "
            "to this tournament. Leave off to keep them unlinked."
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
            "league_type",
        ]
        widgets = {
            "notes": forms.Textarea(attrs={"rows": 3}),
            "preferences": forms.Textarea(attrs={"rows": 3}),
        }

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, tournament=tournament, **kwargs)
        self._linked_user = None
        self._previous_user_id = self.instance.user_id
        self.leagues = list(tournament.leagues.all())
        # Evaluated once: assigned_role_groups pairs these with the field's subwidgets.
        self.options = role_options(tournament)
        self.fields["experience"].queryset = tournament.volunteer_events.all()
        self.fields["assigned_roles"].choices = [(o.token, o.label) for o in self.options]
        self.fields["league_type"].choices = [("", "— not set —"), *League.Type.choices]
        self._shown = set()

        volunteer = self.instance
        if volunteer.pk is not None:
            held = assigned_tokens(tournament, [volunteer])[volunteer.pk]
            # What this form displays as built-in roles: only these can be taken away by it.
            self._shown = held & {o.token for o in self.options if o.builtin}
            initial = {
                "experience": list(volunteer.experience.values_list("pk", flat=True)),
                "assigned_roles": sorted(held),
                "link_account": volunteer.user_id is not None,
            }
            for name, value in initial.items():
                self.fields[name].initial = value
        else:
            # A suggestion, not a reservation: the host may overwrite or clear it, and the
            # unique constraint still has the last word if two hosts add at once.
            self.fields["external_id"].initial = next_external_id(tournament)
            self.fields["external_id"].help_text = (
                "Suggested: the next free number. Overwrite it with the id from the "
                "system this person came from, or clear it."
            )

    def profile_fields(self):
        """The model's own columns, rendered as a plain block above the grouped extras.

        ``preferences`` and ``league_type`` sit under their own heading instead.
        """
        return [
            self[name] for name in self._meta.fields if name not in ("preferences", "league_type")
        ]

    def assigned_role_groups(self):
        """Role checkboxes grouped: built-in roles, general roles, then each league's."""
        by_group: dict[int | str | None, list] = {}
        for option, box in zip(self.options, self["assigned_roles"].subwidgets, strict=True):
            by_group.setdefault(option.group_key, []).append(box)
        groups = []
        if BUILTIN_GROUP in by_group:
            groups.append({"label": BUILTIN_GROUP_LABEL, "boxes": by_group[BUILTIN_GROUP]})
        if None in by_group:
            groups.append({"label": "General roles", "boxes": by_group[None]})
        groups += [
            {"label": league_label(league), "boxes": by_group[league.pk]}
            for league in self.leagues
            if league.pk in by_group
        ]
        return groups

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
        if email and self._taken(email=email):
            self.add_error(
                "email", "Another volunteer in this tournament already uses that email address."
            )
        external_id = (cleaned.get("external_id") or "").strip()
        if external_id and self._taken(external_id=external_id):
            self.add_error(
                "external_id", "Another volunteer in this tournament already has that id."
            )
        staff = [
            option.label
            for option in self.options
            if option.token in ROLES and option.token in (cleaned.get("assigned_roles") or ())
        ]
        if staff and not cleaned.get("link_account"):
            self.add_error(
                "link_account",
                f"{', '.join(staff)} "
                f"{'is a staff role' if len(staff) == 1 else 'are staff roles'}, given to a "
                "login account: keep this ticked, or untick the staff roles.",
            )
        if cleaned.get("link_account"):
            if not email:
                self.add_error(
                    "link_account", "Add an email address first: the account is keyed on it."
                )
            else:
                self._linked_user = get_user_model().objects.filter(email__iexact=email).first()
                if self._linked_user is not None and self._taken(user=self._linked_user):
                    self.add_error(
                        "link_account",
                        "That account is already linked to another volunteer in this tournament.",
                    )
        return cleaned

    def save(self, commit=True):
        if not self.cleaned_data.get("link_account"):
            self.instance.user = None
        else:
            email = self.cleaned_data["email"].strip().lower()
            users = get_user_model().objects
            # Re-checked: the address may have signed up since clean() ran.
            self.instance.user = (
                self._linked_user or users.filter(email__iexact=email).first()
            ) or users.create_user(email=email)
        return super().save(commit=commit)

    def sync_related(self, volunteer, *, granted_by) -> list[str]:
        """Write the proxy fields; called inside the view's transaction.

        Returns the staff role keys newly granted (``core.builtin_roles.assign_roles``).
        """
        data = self.cleaned_data
        volunteer.experience.set(data["experience"])
        sync_referee(volunteer)  # the name or the account may have changed
        return assign_roles(
            volunteer, data["assigned_roles"], granted_by=granted_by, shown=self._shown
        )
