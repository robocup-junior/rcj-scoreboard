"""Volunteer profile + the two host-configurable setup tables.

``VolunteerForm`` carries proxy fields the model has no column for: ticked experience,
two ranked league selects, preferred and assigned roles, and an opt-in login account.
The view pins ``tournament`` and calls :meth:`VolunteerForm.sync_related` after save,
inside its transaction.
"""

from django import forms
from django.contrib.auth import get_user_model

from core.forms.team import PinnedParentUniqueMixin
from core.models import (
    Volunteer,
    VolunteerAssignment,
    VolunteerEvent,
    VolunteerLeaguePreference,
    VolunteerRole,
    VolunteerRolePreference,
)
from core.models_volunteer import next_external_id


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
    class Meta:
        model = VolunteerRole
        fields = ["league", "name", "position"]

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, tournament=tournament, **kwargs)
        league_field = self.fields["league"]
        league_field.queryset = tournament.leagues.all()
        league_field.empty_label = "— general role (no league) —"
        league_field.label_from_instance = league_label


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
    league_choice_1 = forms.ModelChoiceField(
        queryset=None,
        required=False,
        label="Preferred league — 1st choice",
        empty_label="— no preference —",
    )
    league_choice_2 = forms.ModelChoiceField(
        queryset=None,
        required=False,
        label="Preferred league — 2nd choice",
        empty_label="— none —",
    )
    role_preferences = forms.ModelMultipleChoiceField(
        queryset=VolunteerRole.objects.none(),
        widget=forms.CheckboxSelectMultiple,
        required=False,
        label="Preferred roles",
        help_text="Tick everything this volunteer would be happy to do.",
    )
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
            "assigned_league",
            "notes",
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
        for name in ("league_choice_1", "league_choice_2", "assigned_league"):
            self.fields[name].queryset = tournament.leagues.all()
            self.fields[name].label_from_instance = league_label
        self.fields["assigned_league"].empty_label = "— not assigned yet —"

        volunteer = self.instance
        if volunteer.pk is not None:
            # Only the top two ranks are editable here; an import may have stored more.
            stored = dict(volunteer.league_preferences.values_list("rank", "league_id"))
            initial = {
                "league_choice_1": stored.get(1),
                "league_choice_2": stored.get(2),
                "role_preferences": list(
                    volunteer.role_preferences.values_list("role_id", flat=True)
                ),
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
        """The model's own columns, rendered as a plain block above the grouped extras."""
        return [self[name] for name in self._meta.fields]

    def role_pref_groups(self):
        """Role checkboxes grouped by league, one block per league plus the general roles.

        Each group carries its league pk so the page can show only the groups matching the
        two league selects; ``clean`` re-checks that server-side.
        """
        subwidgets = self["role_preferences"].subwidgets
        by_league: dict[int | None, list] = {}
        for role, box in zip(self.pref_roles, subwidgets, strict=True):
            by_league.setdefault(role.league_id, []).append(box)
        groups = [
            {"league_pk": league.pk, "label": league_label(league), "boxes": by_league[league.pk]}
            for league in self.pref_leagues
            if league.pk in by_league
        ]
        if None in by_league:
            groups.append({"league_pk": "", "label": "General roles", "boxes": by_league[None]})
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
        first = cleaned.get("league_choice_1")
        second = cleaned.get("league_choice_2")
        if second is not None and second == first:
            self.add_error("league_choice_2", "Pick a different league for the second choice.")

        # Role wishes only make sense inside a league the volunteer asked for; roles with
        # no league are general and always allowed.
        chosen = {league.pk for league in (first, second) if league is not None}
        stray = sorted(
            str(role)
            for role in cleaned.get("role_preferences") or []
            if role.league_id is not None and role.league_id not in chosen
        )
        if stray:
            self.add_error(
                "role_preferences",
                f"Pick the league first: {', '.join(stray)} "
                "belong(s) to a league that is not one of the two choices above.",
            )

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
        # Deleted wholesale first: swapping two ranks would trip the unique rank index.
        volunteer.league_preferences.all().delete()
        picked = [league for league in (data["league_choice_1"], data["league_choice_2"]) if league]
        # A second choice without a first simply becomes the first.
        VolunteerLeaguePreference.objects.bulk_create(
            VolunteerLeaguePreference(volunteer=volunteer, league=league, rank=rank)
            for rank, league in enumerate(picked, start=1)
        )
        VolunteerRolePreference.sync(volunteer, (role.pk for role in data["role_preferences"]))
        VolunteerAssignment.sync(volunteer, (role.pk for role in data["assigned_roles"]))
