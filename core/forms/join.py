"""The volunteer form: one form for applying on the tournament page and through a join link."""

from django import forms
from django.conf import global_settings
from django.db.models import Case, F, IntegerField, When

from core.concurrency import ModelForm, TokenFormMixin, posted_token_matches, snapshot_token
from core.forms.person_fields import (
    BOX_FIELDS,
    DAYS_FIELD,
    NOTICE_FIELD,
    AvailabilityFieldsMixin,
    ConsentFieldsMixin,
    QualificationFieldsMixin,
    dietary_fields,
    dietary_section_present,
    initial_values,
)
from core.forms.referee_card import CARD_FIELDS, RefereeCardMixin
from core.models import JoinLink, Tournament
from core.people.applications import applicant_person
from core.people.default_roles import RoleTick, role_ticks
from core.people.models import Person, Role
from core.people.registration import offered as registration_offered
from core.people.service import (
    REFEREE_SUMMARY,
    assignable_roles,
    permission_role,
    referee_role,
)
from core.roles import ROLES, Sport
from core.web.widgets import PickList, PickOne, RankedChoiceField, RankedPicker
from documents.review_offers import (
    MIN_TOTAL,
    TOO_FEW,
    ReviewCountsMixin,
    offer_counts,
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


def wish_label(role) -> str:
    """A role as the wish picker names it: "Sport: Name" for a role of a sport without a league
    ("Soccer: Referee", "Rescue: Judge"), one pattern for all; a league role keeps its league's
    short name ("IR Judge") and a role of no sport its own name."""
    sport = Sport(role.sport).label if role.sport else ""
    if role.league_id or not sport:
        return role.label
    name = role.name
    if name.casefold().startswith(sport.casefold()):
        name = name[len(sport) :].lstrip(": ").strip() or name
    return f"{sport}: {name[:1].upper()}{name[1:]}"


#: The two questions of an international tournament, in the card "RoboCup registration".
REGISTRATION_FIELDS = ("registration_support", "symposium_attending")


def registration_fields() -> dict:
    """The volunteer's questions about their RoboCup registration in Cvent and the symposium."""
    return {
        "registration_support": Person._meta.get_field("registration_support").formfield(
            label="Do you need help with your RoboCup registration?",
            help_text="Free registration may be available for accepted volunteers.",
        ),
        "symposium_attending": Person._meta.get_field("symposium_attending").formfield(
            label="Will you attend the RoboCup Symposium?", help_text=""
        ),
    }


def _sport_rank():
    """Order roles by sport (general first, then Rescue, OnStage, Soccer), league, name."""
    return Case(
        *(When(sport=sport.value, then=n) for n, sport in enumerate(Sport.ordered(), start=1)),
        default=0,
        output_field=IntegerField(),
    )


class JoinSettingsForm(ModelForm):
    """The three join switches live on separate cards, each saved independently: ``fields``
    names those of the card. A card posts every switch it shows, so an unticked one means off."""

    class Meta:
        model = Tournament
        fields = (
            "accept_volunteer_requests",
            "volunteers_may_decide_requests",
            "show_join_link_to_members",
        )

    def __init__(self, *args, fields, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields = {
            key: field
            for key, field in self.fields.items()
            if key in fields or key == self.token_field
        }


#: The value of the join link grid's tick for the referee role.
REFEREE_TICK = "referee"


class JoinLinkForm(TokenFormMixin, forms.Form):
    """A join link of ``tournament`` as ``actor`` edits it (``instance``), or a new one (None).

    The roles are ticked by key in ``role_groups``. A key the list does not offer ``actor`` is
    dropped: a role they may not give, a committee role, host. A post without the tick list
    leaves the roles as they are, and one without the Active box leaves ``active``. The
    snapshot uses the saved role IDs.
    """

    token_required = False
    use_version = False
    token_extra_fields = ("code", "revoked_at")
    label = forms.CharField(
        max_length=100,
        error_messages={"required": "Give the join link a label, e.g. Referees."},
    )
    roles = forms.Field(required=False, widget=forms.CheckboxSelectMultiple)
    active = forms.BooleanField(required=False)
    auto_approve = forms.BooleanField(required=False)

    def __init__(self, *args, tournament, actor, instance=None, **kwargs):
        self.instance, self.tournament, self.actor = instance, tournament, actor
        super().__init__(*args, **kwargs)
        #: The tick list as ``(sport label, [(column label, tick)])`` grid groups.
        self.role_groups = self._role_groups()
        self.ticks = [tick for _, group in self.role_groups for _, tick in group]
        self.fields["roles"].widget.choices = [(tick.key, tick.label) for tick in self.ticks]

    def _role_groups(self) -> list[tuple[str, list]]:
        """The link's roles ticked, or the tournament default, never a committee role (a link
        never gives one). The sport heads its columns: "Rescue: Robot inspector" is "Robot
        inspector", "Soccer: Referee" is "Referee". The referee role closes the soccer group for
        whoever may give it (it has no permission set, so no key of its own)."""
        link, tournament, actor = self.instance, self.tournament, self.actor
        linked = [] if link is None else list(link.roles.all())
        ticked = None if link is None else [role.permission for role in linked]
        groups: dict[str, list] = {}
        for tick in role_ticks(tournament, actor, ticked=ticked):
            role = ROLES[tick.key]
            if not role.committee:
                sport = role.sport.label
                groups.setdefault(sport, []).append((tick.label.removeprefix(f"{sport}: "), tick))
        referee = referee_role(tournament)
        if assignable_roles(actor, tournament).filter(pk=referee.pk).exists():
            tick = RoleTick(
                key=REFEREE_TICK,
                label=referee.name,
                summary=REFEREE_SUMMARY,
                checked=any(role.is_referee for role in linked),
                disabled=False,
            )
            sport = Sport.SOCCER.label
            groups.setdefault(sport, []).append((referee.name.removeprefix(f"{sport}: "), tick))
        return list(groups.items())

    def clean_roles(self) -> list[Role] | None:
        """The roles ticked, None when the post carried no tick list."""
        posted = self.cleaned_data["roles"]
        if not posted and "roles_shown" not in self.data:
            return None
        return [
            referee_role(self.tournament)
            if tick.key == REFEREE_TICK
            else permission_role(self.tournament, tick.key)
            for tick in self.ticks
            if tick.key in posted and not tick.disabled
        ]

    def save(self) -> JoinLink:
        data, link = self.cleaned_data, self.instance
        roles = data["roles"]
        values = {"label": data["label"], "auto_approve": data["auto_approve"]}
        # Only a new code turns a link on again that was deactivated for good.
        if "active_shown" in self.data and not (link and link.is_revoked):
            values["active"] = data["active"]
        if link is None:
            return JoinLink.create_for(
                self.tournament, created_by=self.actor, roles=roles or (), **values
            )
        for name, value in values.items():
            setattr(link, name, value)
        link.save(update_fields=list(values))
        if roles is not None:
            # The tick list shows the permission roles and the referee role; a custom role stays.
            link.roles.set([*link.roles.filter(permission="", is_referee=False), *roles])
        return link


class ApplicationForm(
    QualificationFieldsMixin,
    ReviewCountsMixin,
    RefereeCardMixin,
    AvailabilityFieldsMixin,
    ConsentFieldsMixin,
    forms.Form,
):
    """Names, the role wishes ranked best first (as many as they like), the days they can help
    (the whole day or from-to times) and a few details. The e-mail is the signed-in account's. A
    join link names its roles, so the wishes only add to them. Wishing the Soccer referee role
    (or joining through a link that enlists referees) asks the referee card
    (``core.forms.referee_card``). Wishing a Document reviewer role (or joining through a link
    that gives one) asks how many of each document of its leagues they can review
    (``documents.review_offers``). Last comes the privacy notice to confirm and the two opt-in
    boxes (``core.forms.person_fields``); ``person`` is the record the sender already has here."""

    token = forms.CharField(required=False, widget=forms.HiddenInput)

    @staticmethod
    def application_token(tournament, person):
        if person is None:
            return snapshot_token(tournament, None)
        return snapshot_token(
            person,
            {
                **{name: getattr(person, name) for name in Person.DETAILS},
                "status": person.status,
                "first_name": person.first_name,
                "last_name": person.last_name,
                "preferred_roles": person.preferred_roles,
                "referee_answers": person.referee_answers,
                "availability": list(
                    person.availability.order_by("pk").values_list("starts_at", "ends_at")
                ),
                "offers": offer_counts(person),
                "qualifications": initial_values(person),
            },
        )

    @classmethod
    def start_values(cls, tournament, names, person) -> dict:
        """What every form starts from: the names of ``names`` (the account, or the person who
        sends it again), the token, and the custom qualification values of ``person``, whom the
        application updates (None: nobody yet), so an untouched yes/no box posts back as it is
        stored instead of clearing it."""
        return {
            "first_name": names.first_name,
            "last_name": names.last_name,
            "token": cls.application_token(tournament, person),
            **(initial_values(person) if person else {}),
        }

    def check_application(self, tournament, user):
        """Under the tournament lock, before replacing the volunteer's details."""
        person = applicant_person(tournament, user)
        self.stale = not posted_token_matches(self.application_token(tournament, person), self.data)
        if self.stale:
            self.add_error(None, "This application changed since you opened it.")
        return not self.stale

    first_name = forms.CharField(
        max_length=100, error_messages={"required": "Enter your first name."}
    )
    last_name = forms.CharField(
        max_length=100, error_messages={"required": "Enter your last name."}
    )
    gender = Person._meta.get_field("gender").formfield(widget=PickOne("Gender"))
    age = forms.IntegerField(
        required=False,
        validators=Person._meta.get_field("age").validators,
        widget=forms.NumberInput(attrs={"data-field-short": ""}),
    )
    english_proficiency = Person._meta.get_field("english_proficiency").formfield(
        label="English proficiency", widget=PickOne("English proficiency")
    )
    wish_roles = RankedChoiceField(
        queryset=Role.objects.none(),
        widget=RankedPicker(available_label="Roles", picked_label="Your wishes"),
        label="Roles you would like",
        help_text="Add the roles you'd like, best first.",
    )
    tshirt_size = Person._meta.get_field("tshirt_size").formfield(
        label="T-shirt size", widget=PickOne("T-shirt size")
    )
    languages = forms.MultipleChoiceField(
        required=False,
        widget=PickList(noun="languages selected", rows=8),
        help_text="Every language you speak.",
    )
    application_note = Person._meta.get_field("application_note").formfield(
        label="Note to the organizers",
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="For example your experience, or something the organizers should change.",
    )

    field_order = (
        "first_name",
        "last_name",
        "gender",
        "age",
        "english_proficiency",
        "tshirt_size",
        "languages",
        "dietary",
        "dietary_note",
        "wish_roles",
    )

    def __init__(self, *args, tournament, join_link=None, person=None, **kwargs):
        super().__init__(*args, **kwargs)
        if not tournament.tshirts_enabled or (
            self.is_bound and self.add_prefix("tshirt_size") not in self.data
        ):
            del self.fields["tshirt_size"]
        if tournament.asks_dietary and dietary_section_present(self):
            self.fields.update(dietary_fields(own=True))
        if registration_offered(tournament):
            self.fields.update(registration_fields())
        roles = wish_choices(tournament)
        # By sport, then league and name, so each sport's roles sit together. A link that already
        # signs referees up has no use for the referee wish.
        wishable = roles.order_by(_sport_rank(), F("league__order").asc(nulls_first=True), "name")
        if join_link is not None and join_link.enlists_referee:
            wishable = wishable.exclude(is_referee=True)
        self.fields["wish_roles"].queryset = wishable
        self.fields["wish_roles"].label_from_instance = wish_label
        if join_link is not None and join_link.approves_at_once:
            # The link gives its roles at once: nobody would read wishes.
            del self.fields["wish_roles"]
        else:
            self.fields["wish_roles"].required = join_link is None
            self.fields["wish_roles"].widget.hints = {
                str(pk): text
                for pk, text in wishable.exclude(description="").values_list("pk", "description")
            }
        # The list, plus any stored language that is not on it, so it still shows.
        initial = self.initial.get("languages")
        known = split_languages(initial) if isinstance(initial, str) else list(initial or [])
        self.initial["languages"] = known
        extra = [name for name in known if name not in LANGUAGES]
        self.fields["languages"].choices = [(name, name) for name in [*LANGUAGES, *extra]]
        self.add_availability_fields(tournament)
        self.add_qualification_fields(tournament, changes_only=True)
        self.add_referee_card(tournament, roles if "wish_roles" in self.fields else [], join_link)
        self.card_wish_label = next(
            (wish_label(r) for r in roles if r.is_referee), "Soccer: Referee"
        )
        self._add_review_counts(tournament, roles, join_link)
        self.add_consent_fields(tournament, person)
        # The order of the cards on the page (people/_application_cards.html), which is also the
        # order of ``error_fields``.
        about = self.field_order.index("english_proficiency") + 1
        self.order_fields(
            [
                *self.field_order[:about],
                *self.qualification_names,
                *self.field_order[about:],
                *CARD_FIELDS,
                *(name for name in self.fields if name in self.review_names),
                DAYS_FIELD,
                *(name for name in self.fields if name in self.availability_names),
                *REGISTRATION_FIELDS,
                "application_note",
                NOTICE_FIELD,
                *BOX_FIELDS,
            ]
        )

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

    @property
    def error_fields(self) -> list:
        """The bound fields that have errors, in page order: what ``_error_summary.html`` lists."""
        return [self[name] for name in self.fields if name in self.errors]

    def clean_languages(self) -> str:
        """The names in the list's order, comma-separated."""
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
        self.clean_availability(cleaned)
        self.clean_referee_card(cleaned, cleaned.get("wish_roles") or [])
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

    def application(self) -> dict:
        """What was sent, as :func:`core.people.applications.record_application` takes it. The
        details and the review numbers are those the form asked for."""
        data = self.cleaned_data
        return {
            "first_name": data["first_name"],
            "last_name": data["last_name"],
            "wishes": list(data.get("wish_roles") or []),
            "details": {name: data[name] for name in Person.DETAILS if name in data},
            "review_counts": self.review_values(self.review_shown),
            "referee_answers": self.referee_answers(),
            "availability": self.availability_picks(),
            "qualifications": self.qualification_values(),
        }
