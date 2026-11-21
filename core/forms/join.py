"""The volunteer form: one form for applying on the tournament page and through a join link."""

from django import forms
from django.conf import global_settings

from core.applications import DETAILS
from core.hours import day_label, tournament_days
from core.models_people import Person, Role
from core.roles import ROLES
from core.widgets import PickList, RankedChoiceField, RankedPicker
from documents.review_offers import (
    MIN_TOTAL,
    TOO_FEW,
    ReviewCountsMixin,
    reviewable_documents,
    role_league_ids,
)

#: Every language a volunteer can pick: Django's language names in English, once each.
LANGUAGES = sorted({str(name) for _, name in global_settings.LANGUAGES})


def split_languages(value: str) -> list[str]:
    """The names of a stored ``languages`` value (comma-separated, as typed before the list)."""
    return [name.strip() for name in (value or "").split(",") if name.strip()]


def wish_choices(tournament):
    """The roles someone can wish for: the tournament's roles except the committee seats."""
    committees = [key for key, role in ROLES.items() if role.committee]
    return (
        Role.objects.filter(tournament=tournament)
        .exclude(permission__in=committees)
        .select_related("league")
    )


class VolunteerForm(ReviewCountsMixin, forms.Form):
    """Names, the role wishes ranked best first (as many as they like), the days they can help
    and a few details. The e-mail is the signed-in account's. A join link names its roles, so
    the wishes only add to them; one that enlists referees also asks which leagues they can
    and want to referee (R32). Wishing a Document reviewer role (or joining through a link that
    gives one) asks how many of each document of its leagues they can review
    (``documents.review_offers``)."""

    first_name = forms.CharField(max_length=100)
    last_name = forms.CharField(max_length=100)
    gender = Person._meta.get_field("gender").formfield()
    age = forms.IntegerField(required=False, validators=Person._meta.get_field("age").validators)
    wish_roles = RankedChoiceField(
        queryset=Role.objects.none(),
        widget=RankedPicker(available_label="Roles", picked_label="Your wishes"),
        label="Roles you would like",
        help_text="Add the roles you would like and put your first choice at the top.",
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
    languages = forms.MultipleChoiceField(
        required=False,
        widget=PickList(noun="languages selected", rows=8),
        help_text="Every language you speak.",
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
        self.fields["wish_roles"].queryset = roles
        self.fields["wish_roles"].label_from_instance = lambda role: role.label
        if join_link is not None and join_link.approves_at_once:
            # The link gives its roles at once: nobody would read wishes.
            del self.fields["wish_roles"]
        else:
            self.fields["wish_roles"].required = join_link is None
        # The list, plus any language typed before it existed, so a stored value still shows.
        initial = self.initial.get("languages")
        known = split_languages(initial) if isinstance(initial, str) else list(initial or [])
        self.initial["languages"] = known
        extra = [name for name in known if name not in LANGUAGES]
        self.fields["languages"].choices = [(name, name) for name in [*LANGUAGES, *extra]]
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
        else:
            self._add_review_counts(tournament, roles, join_link)

    #: The least a Document reviewer wish asks for in total (shown in the section).
    review_min = MIN_TOTAL
    #: The ids of the roles whose documents are listed whatever is wished: the join link's.
    review_always: list = []
    #: ``{role id: league ids}`` of the roles (wishable or the link's) that review documents.
    review_covers: dict = {}
    #: The listed documents of the leagues wished for, set by ``clean``.
    review_shown: list = []

    def _add_review_counts(self, tournament, roles, join_link) -> None:
        """A number field per document a wishable or the link's Document reviewer role covers;
        each document gets ``review_role_ids``, the ids of those roles, for the page's script."""
        leagues = list(tournament.leagues.all())
        link_roles = list(join_link.roles.select_related("league")) if join_link else []
        wishable = list(roles) if "wish_roles" in self.fields else []
        covers = {role.pk: role_league_ids(role, leagues) for role in [*wishable, *link_roles]}
        self.review_covers = {pk: ids for pk, ids in covers.items() if ids}
        self.review_always = [role.pk for role in link_roles if role.pk in self.review_covers]
        league_ids = set().union(*self.review_covers.values())
        documents = reviewable_documents(tournament, league_ids) if league_ids else []
        for doc in documents:
            doc.review_role_ids = " ".join(
                str(pk) for pk, ids in self.review_covers.items() if doc.league_id in ids
            )
        self.add_review_fields(documents)

    def __iter__(self):
        """The fields but the review numbers, which ``people/_review_counts.html`` lays out."""
        names = self.review_names
        return (field for field in super().__iter__() if field.name not in names)

    @property
    def review_after(self) -> str:
        """The field the review numbers follow: the wishes, else none (they go last)."""
        return "wish_roles" if "wish_roles" in self.fields else ""

    def clean_wanted_leagues(self):
        """Wanting a league implies being able to: ``leagues`` then holds both (R32)."""
        wanted = list(self.cleaned_data.get("wanted_leagues") or [])
        can = list(self.cleaned_data.get("leagues") or [])
        self.cleaned_data["leagues"] = can + [league for league in wanted if league not in can]
        return wanted

    def clean_languages(self) -> str:
        """Stored as before: the names in the list's order, comma-separated."""
        picked = set(self.cleaned_data["languages"])
        choices = [name for name, _ in self.fields["languages"].choices]
        value = ", ".join(name for name in choices if name in picked)
        limit = Person._meta.get_field("languages").max_length
        if len(value) > limit:
            raise forms.ValidationError(f"Pick fewer languages ({limit} characters at most).")
        return value

    def clean(self):
        cleaned = super().clean()
        if self.review_documents:
            self._clean_review_counts(cleaned)
        if (
            "leagues" in self.fields
            and not self.offer_only
            and not self.errors
            and not cleaned.get("leagues")
        ):
            self.add_error("leagues", "Pick at least one league you can or want to referee.")
        return cleaned

    def _clean_review_counts(self, cleaned) -> None:
        """Keep the numbers of the documents of the leagues the wished (and the link's) Document
        reviewer roles cover and clear the others, errors and all; the kept ones add up to at
        least ``MIN_TOTAL``."""
        picked = {role.pk for role in cleaned.get("wish_roles") or []} | set(self.review_always)
        league_ids = set().union(*(self.review_covers.get(pk, set()) for pk in picked))
        self.review_shown = [doc for doc in self.review_documents if doc.league_id in league_ids]
        for doc in self.review_documents:
            if doc not in self.review_shown:
                name = self.review_name(doc)
                self._errors.pop(name, None)
                cleaned[name] = None
        names = [self.review_name(doc) for doc in self.review_shown]
        if not names or any(name in self._errors for name in names):
            return
        if sum(cleaned.get(name) or 0 for name in names) < MIN_TOTAL:
            self.add_error(None, TOO_FEW)

    def review_counts(self) -> dict:
        """``{document: count or None}`` of the documents of the wished leagues."""
        return self.review_values(self.review_shown)

    def wishes(self) -> list[Role]:
        """The wished roles, best first."""
        return list(self.cleaned_data.get("wish_roles") or [])

    def details(self) -> dict:
        """The application fields stored on the person as sent (those the form asked for)."""
        return {name: self.cleaned_data[name] for name in DETAILS if name in self.cleaned_data}
