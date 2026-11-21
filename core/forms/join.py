"""The volunteer form: one form for applying on the tournament page and through a join link."""

from django import forms

from core.applications import DETAILS
from core.hours import day_label, tournament_days
from core.models_people import Person, Role
from core.roles import ROLES
from core.widgets import PickList

#: The ranked wish fields, best first.
WISH_FIELDS = ("wish_1", "wish_2", "wish_3")


def wish_choices(tournament):
    """The roles someone can wish for: the tournament's roles except the committee seats."""
    committees = [key for key, role in ROLES.items() if role.committee]
    return (
        Role.objects.filter(tournament=tournament)
        .exclude(permission__in=committees)
        .select_related("league")
    )


class VolunteerForm(forms.Form):
    """Names, up to three ranked role wishes, the days they can help and a few details. The
    e-mail is the signed-in account's. A join link names its roles, so the wishes only add to
    them; one that enlists referees also asks which leagues they can and want to referee (R32)."""

    first_name = forms.CharField(max_length=100)
    last_name = forms.CharField(max_length=100)
    gender = Person._meta.get_field("gender").formfield()
    age = forms.IntegerField(required=False, validators=Person._meta.get_field("age").validators)
    wish_1 = forms.ModelChoiceField(queryset=Role.objects.none(), label="First wish")
    wish_2 = forms.ModelChoiceField(
        queryset=Role.objects.none(), label="Second wish", required=False
    )
    wish_3 = forms.ModelChoiceField(
        queryset=Role.objects.none(), label="Third wish", required=False
    )
    leagues = forms.ModelMultipleChoiceField(
        queryset=None,
        widget=PickList,
        required=False,  # ``clean`` asks for one here or under "Want to referee"
        label="Can referee",
        help_text="Every league you are able to referee. The planner only gives you these.",
    )
    wanted_leagues = forms.ModelMultipleChoiceField(
        queryset=None,
        widget=PickList,
        required=False,
        label="Want to referee",
        help_text=(
            "Of those, the leagues you would prefer. Ticking one here also ticks it under "
            '"Can referee". The planner gives you these first and the others only when it has to.'
        ),
    )
    days_available = forms.MultipleChoiceField(
        label="Days you can help", required=False, widget=PickList
    )
    tshirt_size = Person._meta.get_field("tshirt_size").formfield(label="T-shirt size")
    languages = Person._meta.get_field("languages").formfield(
        help_text="The languages you speak, e.g. English, German."
    )
    application_note = Person._meta.get_field("application_note").formfield(
        label="Note to the organizers",
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Optional, e.g. your experience.",
    )

    #: The leagues only offer to referee, nobody needs them now (set in ``__init__``).
    offer_only = False

    def __init__(self, *args, tournament, join_link=None, **kwargs):
        super().__init__(*args, **kwargs)
        roles = wish_choices(tournament)
        for name in WISH_FIELDS:
            self.fields[name].queryset = roles
            self.fields[name].label_from_instance = lambda role: role.label
        if join_link is not None and join_link.approves_at_once:
            # The link gives its roles at once: nobody would read wishes.
            for name in WISH_FIELDS:
                del self.fields[name]
        else:
            self.fields["wish_1"].required = join_link is None
        self.fields["days_available"].choices = [
            (day.isoformat(), day_label(day)) for day in tournament_days(tournament)
        ]
        leagues = tournament.leagues.order_by("order", "abbrev")
        if join_link is not None and join_link.enlists_referee and leagues.exists():
            for name in ("leagues", "wanted_leagues"):
                self.fields[name].queryset = leagues
                # League.__str__ appends the tournament, which the page heading already names.
                self.fields[name].label_from_instance = lambda league: league.name
            # At once without the referee role, the leagues are an offer to referee that waits
            # for a decider (Ruling AT): optional.
            self.offer_only = join_link.approves_at_once and not join_link.gives_referee
            if self.offer_only:
                self.fields["leagues"].help_text = (
                    "Optional: tick leagues to offer to referee. The organizers decide on it; "
                    "you join as a volunteer now either way."
                )
        else:
            del self.fields["leagues"]
            del self.fields["wanted_leagues"]
        if join_link is not None and tournament.uses_slot_manager:
            # Volunteers apply in the slot manager; a join link only adds walk-ins on site,
            # so it asks for the name and nothing else.
            for name in list(self.fields):
                if name not in ("first_name", "last_name"):
                    del self.fields[name]

    def clean_wanted_leagues(self):
        """Wanting a league implies being able to: ``leagues`` then holds both (R32)."""
        wanted = list(self.cleaned_data.get("wanted_leagues") or [])
        can = list(self.cleaned_data.get("leagues") or [])
        self.cleaned_data["leagues"] = can + [league for league in wanted if league not in can]
        return wanted

    def clean(self):
        cleaned = super().clean()
        seen = set()
        for name in WISH_FIELDS:
            role = cleaned.get(name)
            if role is None:
                continue
            if role.pk in seen:
                self.add_error(name, "You picked this role already. Pick each role once.")
            seen.add(role.pk)
        if (
            "leagues" in self.fields
            and not self.offer_only
            and not self.errors
            and not cleaned.get("leagues")
        ):
            self.add_error("leagues", "Pick at least one league you can or want to referee.")
        return cleaned

    def wishes(self) -> list[Role]:
        """The wished roles, best first."""
        return [self.cleaned_data[name] for name in WISH_FIELDS if self.cleaned_data.get(name)]

    def details(self) -> dict:
        """The application fields stored on the person as sent (those the form asked for)."""
        return {name: self.cleaned_data[name] for name in DETAILS if name in self.cleaned_data}
