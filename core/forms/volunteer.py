"""Volunteer profile + the two host-configurable setup tables.

``VolunteerForm`` carries proxy fields the model has no column for: ticked experience,
ranked preferred roles, assigned roles, and an opt-in login account. The view pins
``tournament`` and calls :meth:`VolunteerForm.sync_related` after save, inside its
transaction.
"""

from django import forms
from django.contrib.auth import get_user_model
from django.db import transaction

from core.forms.team import PinnedParentUniqueMixin
from core.models import (
    League,
    Volunteer,
    VolunteerAssignment,
    VolunteerEvent,
    VolunteerRole,
    VolunteerRolePreference,
)
from core.models_volunteer import next_external_id

AUTO_LEAGUE_TYPE_LABEL = "Auto (from 1st preferred role)"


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
    """Edit one role. New roles go through :class:`VolunteerRoleCreateForm`."""

    class Meta:
        model = VolunteerRole
        fields = ["league", "name", "position"]

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, tournament=tournament, **kwargs)
        league_field = self.fields["league"]
        league_field.queryset = tournament.leagues.all()
        league_field.empty_label = "— general role (no league) —"
        league_field.label_from_instance = league_label


class VolunteerRoleCreateForm(forms.Form):
    """One name, any number of leagues: a role per ticked league, or one general role."""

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

    def clean(self):
        cleaned = super().clean()
        name = (cleaned.get("name") or "").strip()
        if not name or "leagues" not in cleaned:
            return cleaned
        cleaned["name"] = name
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
        with transaction.atomic():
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
    role_preferences = forms.ModelMultipleChoiceField(
        queryset=VolunteerRole.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        required=False,
        label="Preferred roles",
        help_text=(
            "Tick in order of preference: the first role ticked is the first choice, and "
            "its league sets the volunteer's league type."
        ),
    )
    # The click order as comma-separated role pks; volunteer.js keeps it in step. Without
    # JS it stays as rendered and newly ticked roles rank after it in page order.
    role_order = forms.CharField(required=False, widget=forms.HiddenInput)
    assigned_roles = forms.ModelMultipleChoiceField(
        queryset=VolunteerRole.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        required=False,
        help_text="The roles this volunteer actually got, regardless of what they asked for.",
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
            "league_type",
        ]
        widgets = {"notes": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, tournament=tournament, **kwargs)
        self._linked_user = None
        self.pref_leagues = list(tournament.leagues.all())
        roles = tournament.volunteer_roles.select_related("league")
        # Evaluated once: role_pref_groups pairs these rows with the field's subwidgets.
        self.pref_roles = list(roles)
        self.fields["experience"].queryset = tournament.volunteer_events.all()
        self.fields["assigned_roles"].queryset = roles
        self.fields["role_preferences"].queryset = roles
        self.fields["league_type"].choices = [("", AUTO_LEAGUE_TYPE_LABEL), *League.Type.choices]

        volunteer = self.instance
        if volunteer.pk is not None:
            ranked = list(
                volunteer.role_preferences.order_by("rank").values_list("role_id", flat=True)
            )
            initial = {
                "role_preferences": ranked,
                "role_order": ",".join(map(str, ranked)),
                "experience": list(volunteer.experience.values_list("pk", flat=True)),
                "assigned_roles": list(volunteer.assignments.values_list("role_id", flat=True)),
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

        ``league_type`` sits with the preferences it is derived from instead.
        """
        return [self[name] for name in self._meta.fields if name != "league_type"]

    def role_pref_groups(self):
        """Role checkboxes grouped by league, one block per league plus the general roles."""
        subwidgets = self["role_preferences"].subwidgets
        by_league: dict[int | None, list] = {}
        for role, box in zip(self.pref_roles, subwidgets, strict=True):
            by_league.setdefault(role.league_id, []).append(box)
        groups = [
            {"label": league_label(league), "boxes": by_league[league.pk]}
            for league in self.pref_leagues
            if league.pk in by_league
        ]
        if None in by_league:
            groups.append({"label": "General roles", "boxes": by_league[None]})
        return groups

    def _taken(self, **lookup) -> bool:
        """Another volunteer in this tournament already holds ``lookup``."""
        return (
            Volunteer.objects.filter(tournament=self.instance.tournament, **lookup)
            .exclude(pk=self.instance.pk or 0)
            .exists()
        )

    def _ranked(self, roles) -> list:
        """``roles`` in click order; any the order does not mention follow in page order."""
        order = [
            int(pk)
            for pk in (self.cleaned_data.get("role_order") or "").split(",")
            if pk.strip().isdigit()
        ]
        clicked = {pk: index for index, pk in reversed(list(enumerate(order)))}
        # As role_pref_groups lays them out: league blocks first, general roles last.
        on_page = {
            role.pk: (role.league_id is None, index) for index, role in enumerate(self.pref_roles)
        }
        return sorted(roles, key=lambda role: (clicked.get(role.pk, len(order)), on_page[role.pk]))

    def clean(self):
        cleaned = super().clean()
        if "role_preferences" in cleaned:
            cleaned["role_preferences"] = self._ranked(cleaned["role_preferences"])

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

    def sync_related(self, volunteer):
        """Write the proxy fields; called inside the view's transaction."""
        data = self.cleaned_data
        volunteer.experience.set(data["experience"])
        VolunteerRolePreference.sync(volunteer, (role.pk for role in data["role_preferences"]))
        VolunteerAssignment.sync(volunteer, (role.pk for role in data["assigned_roles"]))
