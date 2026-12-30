"""The volunteer form: one form for applying on the tournament page and through a join link."""

from django import forms
from django.db.models import Case, Exists, F, IntegerField, Q, When
from django.utils.formats import date_format
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _

from core.concurrency import ModelForm, TokenFormMixin, posted_token_matches, snapshot_token
from core.forms.availability import DAYS_FIELD, AvailabilityFieldsMixin
from core.forms.consent import BOX_FIELDS, NOTICE_FIELD, ConsentFieldsMixin
from core.forms.dietary import (
    clean_dietary,
    dietary_fields,
    dietary_section_present,
    fill_dietary_text,
)
from core.forms.form_texts import apply_texts
from core.forms.profile import AboutYouFields
from core.forms.qualification_fields import QualificationFieldsMixin, initial_values
from core.forms.referee_card import CARD_FIELDS, RefereeCardMixin
from core.forms.spoken import SpokenLanguagesField
from core.forms.translations import TranslationsMixin
from core.forms.travel import TRAVEL_TIMES, TravelTimesMixin
from core.i18n import content
from core.models import Tournament
from core.people.applications import DETAILS, UNDECIDED, applicant_person, wished_roles
from core.people.approval_models import ApprovalMode
from core.people.groups import GENERAL, chosen_groups, group_choices
from core.people.models import Person, Role
from core.people.names import shown_role, shown_role_label, shown_role_name
from core.people.past_tournaments import label as entry_label
from core.people.profile import ANSWERS, NAMES
from core.people.service import REFEREE_ROLE
from core.roles import ROLES, SPORTS_ORDERED, Sport
from core.web.widgets import PickList, RankedChoiceField, RankedPicker
from documents.review_offers import (
    MIN_TOTAL,
    TOO_FEW,
    ReviewCountsMixin,
    offer_counts,
    reviewable_documents,
    role_league_ids,
)


def wish_choices(tournament, person=None, *, every=False):
    """The roles someone can wish for: the tournament's roles that the form offers, never a
    committee seat. ``person`` keeps the wishes they already have; ``every``: also the roles
    that organizers took off the form. When none is left on it (the last one was deleted), it
    offers them all: without a role to pick nobody could apply."""
    committees = [key for key, role in ROLES.items() if role.committee]
    # Through the tournament, so each role has it at hand for its translations.
    roles = tournament.roles.exclude(permission__in=committees).select_related("league")
    if every:
        return roles
    ticked = roles.filter(on_volunteer_form=True)
    offered = Q(on_volunteer_form=True) | ~Exists(ticked)
    if person is not None and person.preferred_roles:
        offered |= Q(pk__in=[role.pk for role in wished_roles(person, roles)])
    return roles.filter(offered)


def wish_label(role) -> str:
    """A role as the wish picker names it: "Sport: Name" for a role of a sport without a league
    ("Soccer: Referee", "Rescue: Judge"), one pattern for all; a league role keeps its league's
    short name ("IR Judge") and a role of no sport its own name. A translated built-in name says
    its sport already."""
    sport = Sport(role.sport).label if role.sport else ""
    if role.league_id or not sport:
        return shown_role_label(role)
    name = shown_role(role)
    if name == shown_role_name(role.name) != role.name:
        return name
    if name.casefold().startswith(sport.casefold()):
        name = name[len(sport) :].lstrip(": ").strip() or name
    return f"{sport}: {name[:1].upper()}{name[1:]}"


#: The two questions of the card "Accommodation and visa support", each where it is offered.
SUPPORT_FIELDS = ("accommodation_support", "visa_letter")
#: What the card of the days asks besides them.
TRAVEL_FIELDS = ("availability_note", "travelling_with_team", "team_name")


def _tick(name, label, help_text=""):
    return Person._meta.get_field(name).formfield(
        label=label,
        help_text=help_text,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )


def support_fields(tournament) -> dict:
    """What ``tournament`` offers: accommodation (they ask for the nights once they are accepted),
    a visa invitation letter and the RoboCup Symposium."""
    fields = {}
    if tournament.accommodation_enabled:
        fields["accommodation_support"] = _tick(
            "accommodation_support",
            _("I would like accommodation support"),
            _(
                "Do you need help with accommodation? Private shared accommodation for volunteers "
                "may be available. If you are accepted, you choose the nights on your volunteer page."
            ),
        )
    if tournament.visa_letters_offered:
        fields["visa_letter"] = _tick(
            "visa_letter",
            _("I need a visa invitation letter"),
            _(
                "Do you need a visa invitation letter? We suggest waiting for final confirmation "
                "before booking flights and making travel plans."
            ),
        )
    if tournament.symposium_enabled:
        fields["symposium_attending"] = _tick(
            "symposium_attending", _("I plan to attend the RoboCup Symposium")
        )
    return fields


def _sport_rank():
    """Order roles by sport (general first, then Rescue, OnStage, Soccer), league, name."""
    return Case(
        *(When(sport=sport.value, then=n) for n, sport in enumerate(SPORTS_ORDERED, start=1)),
        default=0,
        output_field=IntegerField(),
    )


class JoinSettingsForm(ModelForm):
    """The join switches live on separate cards, each saved independently."""

    class Meta:
        model = Tournament
        fields = (
            "accept_volunteer_requests",
            "show_join_link_to_members",
        )

    def __init__(self, *args, fields, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields = {
            key: field
            for key, field in self.fields.items()
            if key in fields or key == self.token_field
        }


class JoinLinkForm(TranslationsMixin, TokenFormMixin, forms.Form):
    """The host edits permissions by key. The snapshot uses the saved role IDs."""

    token_required = False
    use_version = False
    token_extra_fields = ("code", "revoked_at", "translations")
    translated_fields = ("label",)
    label = forms.CharField(max_length=100)
    roles = forms.MultipleChoiceField(required=False, widget=forms.CheckboxSelectMultiple)
    active = forms.BooleanField(required=False)
    auto_approve = forms.BooleanField(required=False)

    def __init__(self, *args, instance, role_groups, **kwargs):
        self.instance = instance
        super().__init__(*args, **kwargs)
        self.fields["roles"].choices = [
            (tick.key, tick.label) for _, group in role_groups for _, tick in group
        ]
        self.add_translations(instance.tournament)


#: What an application takes from the profile (the age it asks again), and those of them that
#: say something when they are empty: no other language, no tournament yet.
ABOUT_ONCE = (*NAMES, *(name for name in ANSWERS if name != "birth_year"))
MAY_BE_EMPTY = (
    "languages",
    "past_tournaments",
    "dietary",
    "dietary_note",
    "other_limitations",
)
ABOUT_CARD = (
    "first_name",
    "last_name",
    "gender",
    "region",
    "age",
    "english_proficiency",
    "languages",
    "past_tournaments",
    "tshirt_size",
    "dietary",
    "dietary_note",
    "other_limitations",
    "about",
)


def _groups_of(role, leagues) -> list[str]:
    """The answers to the league question that ``role`` belongs to: its league, every league of
    its sport, or General Volunteers."""
    if role.league_id:
        return [str(role.league_id)]
    if role.sport or role.is_referee:
        sport = role.sport or Sport.SOCCER
        return [str(league.pk) for league in leagues if league.league_type == sport]
    return [GENERAL]


def _in_words(field, value) -> str:
    """A stored answer as ``field`` shows it."""
    if isinstance(field, SpokenLanguagesField):
        value = field.prepare_value(value)  # stored as codes in one text
    names = {str(key): str(label) for key, label in getattr(field, "choices", ())}
    values = value if isinstance(value, list) else [value] if value else []
    return ", ".join(
        entry_label(entry["name"], entry["year"])
        if isinstance(entry, dict)
        else names.get(str(entry), str(entry))
        for entry in values
    )


GUEST_BOXES_HELP = _(
    "This is your choice. To change it later, or to see your application, sign in with the same "
    "email address."
)


class VolunteerForm(
    QualificationFieldsMixin,
    ReviewCountsMixin,
    RefereeCardMixin,
    AvailabilityFieldsMixin,
    ConsentFieldsMixin,
    TravelTimesMixin,
    AboutYouFields,
):
    """Names, the role wishes ranked best first (as many as they like), the days they can help
    (the whole day or from-to times) and a few details. The e-mail is the signed-in account's
    (``signed_out``: asked, and confirmed by ``core.views.apply_confirm``). A
    join link names its roles, so the wishes only add to them. Wishing the Soccer referee role
    (or joining through a link that enlists referees) asks the referee card
    (``core.forms.referee_card``). Wishing a Document reviewer role (or joining through a link
    that gives one) asks how many of each document of its leagues they can review
    (``documents.review_offers``). Last comes the privacy notice to confirm and the two opt-in
    boxes (``core.forms.consent``); ``person`` is the record the sender already has here."""

    token = forms.CharField(required=False, widget=forms.HiddenInput)
    #: Set by ``core.views.apply_confirm``: the answers were typed without seeing the profile, also
    #: when the form is shown again or kept as a draft (``core.people.profile.keep_answers``).
    filled_in_signed_out = forms.BooleanField(required=False, widget=forms.HiddenInput)
    email = forms.EmailField(
        label=_("Your email address"),
        max_length=254,
        widget=forms.EmailInput(attrs={"autocomplete": "email"}),
        help_text=_(
            "We send you a link to confirm this address. Your application is sent once you open it."
        ),
    )

    @staticmethod
    def application_token(tournament, person):
        if person is None:
            return snapshot_token(tournament, None)
        return snapshot_token(
            person,
            {
                **{name: getattr(person, name) for name in DETAILS},
                "status": person.status,
                "first_name": person.first_name,
                "last_name": person.last_name,
                "preferred_roles": person.preferred_roles,
                "preference": person.preferred_groups,
                "referee_answers": person.referee_answers,
                "availability": list(
                    person.availability.order_by("pk").values_list("starts_at", "ends_at")
                ),
                "offers": offer_counts(person),
                "qualifications": initial_values(person),
                "opt_ins": [person.retain_data_at is not None, person.other_events_at is not None],
            },
        )

    def check_application(self, tournament, user):
        """Under the tournament lock, before replacing the volunteer's details."""
        person = applicant_person(tournament, user)
        self.stale = not posted_token_matches(self.application_token(tournament, person), self.data)
        if self.stale:
            self.add_error(None, _("This application changed since you opened it."))
        return not self.stale

    preferred_groups = forms.MultipleChoiceField(
        label=_("Where would you like to help?"),
        widget=PickList(rows=8, label=_("Leagues"), empty=_("Choose one or more")),
        help_text=_(
            "Choose as many as you like. General Volunteers help everywhere, for example at the "
            "registration desk."
        ),
        error_messages={"required": _("Choose at least one league, or General Volunteers.")},
    )
    wish_roles = RankedChoiceField(
        queryset=Role.objects.none(),
        widget=RankedPicker(available_label=_("Roles"), picked_label=_("Your wishes")),
        label=_("Roles you would like"),
        required=False,
        help_text=_("Optional. Add the roles you'd like, best first."),
        error_messages={
            "invalid_choice": _("A role you picked is not offered any more. Check your wishes."),
        },
    )
    availability_note = Person._meta.get_field("availability_note").formfield(
        label=_("Is there something to explain about your days? (optional)"),
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="",
    )
    travelling_with_team = forms.BooleanField(
        required=False,
        label=_("I am travelling with a competing team"),
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
    )
    team_name = Person._meta.get_field("team_name").formfield(label=_("Team name"), help_text="")
    motivation = forms.CharField(
        label=_("Why do you wish to be a volunteer for RoboCup?"),
        max_length=2000,
        widget=forms.Textarea(attrs={"rows": 4}),
        error_messages={"required": _("Tell us why you wish to volunteer.")},
    )
    application_note = Person._meta.get_field("application_note").formfield(
        label=_("Anything else for the organizers? (optional)"),
        widget=forms.Textarea(attrs={"rows": 2}),
        help_text="",
    )

    field_order = ABOUT_CARD

    #: The answers taken from the profile, by field: the form does not ask them.
    taken_from_profile: dict = {}
    #: The same answers in words, ``(question, answer)``, for the volunteer to check.
    profile_rows: list = []

    def __init__(
        self,
        *args,
        tournament,
        join_link=None,
        person=None,
        signed_out=False,
        profile=None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        if not signed_out:
            del self.fields["email"]
        # Typed signed out and sent with an account: neither the profile nor "Retain my data" was
        # shown, so nothing is taken from the one and the other stays not asked, also when the
        # form is shown again (that is the same application).
        typed_signed_out = bool(self["filled_in_signed_out"].value())
        if typed_signed_out:
            profile = None
        # A page opened before the tournament asked for these posts none of them; neither does one
        # that left out what the profile answers, which _take_from_profile fills in.
        saved = profile or {}
        if not tournament.tshirts_enabled or (
            self.is_bound
            and self.add_prefix("tshirt_size") not in self.data
            and not saved.get("tshirt_size")
        ):
            del self.fields["tshirt_size"]
        self.offers_beds = tournament.accommodation_enabled
        self.volunteer_page_slug = tournament.slug
        accepted = person is not None and person.status == Person.Status.APPROVED
        self.asks_times = not (accepted and self.offers_beds)
        if self.asks_times:
            self.localize_times(tournament)
            for name in ("arrival", "departure"):
                # A new applicant starts with the tick; what someone sent, or never answered, stays.
                self.initial.setdefault(f"{name}_unknown", not self.initial.get(f"{name}_at"))
        else:
            for name in TRAVEL_TIMES:
                del self.fields[name]  # asked with their bed, which has a form of its own
        if tournament.asks_dietary and (
            saved.get("dietary") is not None or dietary_section_present(self)
        ):
            self.fields.update(dietary_fields(own=True))
            fill_dietary_text(self)
        self.fields.update(support_fields(tournament))
        # The LOC decides the applications from its region, so an empty one would reach nobody.
        self.fields["region"].required = tournament.approval_mode == ApprovalMode.INTERNATIONAL
        if tournament.start_date:
            self.fields["age"].label = gettext(
                "Age you will be when the tournament starts on %(date)s"
            ) % {"date": date_format(tournament.start_date, "DATE_FORMAT")}
        roles = wish_choices(tournament, person)
        # By sport, then league and name, so each sport's roles sit together. A link that already
        # signs referees up has no use for the referee wish.
        wishable = roles.order_by(_sport_rank(), F("league__order").asc(nulls_first=True), "name")
        if join_link is not None and join_link.enlists_referee:
            wishable = wishable.exclude(is_referee=True)
        self.fields["wish_roles"].queryset = wishable
        self.fields["wish_roles"].label_from_instance = wish_label
        if join_link is not None and join_link.approves_at_once:
            # The link gives its roles at once: nobody would read wishes.
            del self.fields["wish_roles"], self.fields["preferred_groups"]
            self.fields["motivation"].required = self.fields["about"].required = False
        else:
            self._add_league_question(tournament, wishable, join_link, person)
            self.fields["wish_roles"].widget.hints = {
                str(role.pk): text
                for role in wishable
                if (text := content.shown(role, "description"))
            }
        self.fields["languages"].offer_stored(self.initial.get("languages"))
        self.add_availability_fields(tournament)
        self.add_qualification_fields(tournament, changes_only=True)
        self.add_referee_card(tournament, roles if "wish_roles" in self.fields else [], join_link)
        self.card_wish_label = next(
            (wish_label(r) for r in roles if r.is_referee),
            shown_role_name(REFEREE_ROLE),
        )
        # A waiting application sent again replaces its numbers, those for its link's roles too.
        waits = person is not None and person.status in UNDECIDED
        self._add_review_counts(
            tournament, roles, join_link or (person.join_link if waits else None)
        )
        self.add_consent_fields(tournament, person)
        if signed_out or typed_signed_out:
            # Without an account nothing is kept for a next time.
            del self.fields["retain_data"]
            self.boxes_help = GUEST_BOXES_HELP
        # The order of the cards on the page (people/_application_cards.html), which is also the
        # order of ``error_fields``.
        about = self.field_order.index("english_proficiency") + 1
        self.order_fields(
            [
                "email",
                *self.field_order[:about],
                *self.qualification_names,
                *self.field_order[about:],
                "preferred_groups",
                "wish_roles",
                *CARD_FIELDS,
                *(name for name in self.fields if name in self.review_names),
                DAYS_FIELD,
                *(name for name in self.fields if name in self.availability_names),
                *TRAVEL_FIELDS,
                *TRAVEL_TIMES,
                "symposium_attending",
                *SUPPORT_FIELDS,
                "motivation",
                "application_note",
                NOTICE_FIELD,
                *BOX_FIELDS,
            ]
        )
        # The line above the days, only where the tournament offers beds.
        self.takes_longer = (
            gettext(
                "Confirming resources (like accommodation or T-shirts) needs logistics and often "
                "takes longer than being accepted to help."
            )
            if self.offers_beds
            else ""
        )
        apply_texts(self, tournament)
        if profile:
            self._take_from_profile(profile)

    def _add_league_question(self, tournament, roles, join_link, person) -> None:
        """The league first, then the roles, which are optional: static/js/preferred_groups.js
        lists those of the picked leagues (``groups``: the values each role shows for). A
        tournament without leagues has nothing to choose, so it asks for a role instead. Someone
        who came through a join link need not answer either."""
        through_link = join_link is not None or bool(person is not None and person.join_link_id)
        leagues = list(tournament.leagues.all())
        if not leagues:
            del self.fields["preferred_groups"]
            self.fields["wish_roles"].required = not through_link
            return
        field = self.fields["preferred_groups"]
        field.choices = group_choices(leagues)
        field.required = not through_link
        if person is not None:
            self.initial.setdefault("preferred_groups", chosen_groups(person, leagues))
        self.fields["wish_roles"].widget.groups = {
            str(role.pk): " ".join(_groups_of(role, leagues)) for role in roles
        }

    def _take_from_profile(self, profile) -> None:
        """Leave out the questions about the person that ``profile`` (names and answers) already
        answers. One it leaves open is still asked, so the organizers get every answer they
        ask for; except the lists that may well be empty, unless they are required."""
        names = [
            name
            for name in ABOUT_ONCE
            # What was typed counts: a page may have asked it (signed out, or before the profile).
            if name in self.fields and not (self.is_bound and self.add_prefix(name) in self.data)
        ]
        self.taken_from_profile = {
            name: profile.get(name)
            for name in names
            if profile.get(name)
            or (name in profile and name in MAY_BE_EMPTY and not self.fields[name].required)
        }
        self.profile_rows = [
            (self.fields[name].label, words)
            for name in self.taken_from_profile
            if name not in NAMES and (words := _in_words(self.fields[name], profile.get(name)))
        ]
        for name in self.taken_from_profile:
            del self.fields[name]

    @property
    def about_fields(self) -> list:
        """The bound fields of the card "About you", in page order."""
        return [
            self[name] for name in self.fields if name in (*ABOUT_CARD, *self.qualification_names)
        ]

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

    def clean(self):
        cleaned = super().clean()
        cleaned.update(self.taken_from_profile)
        if self.review_documents:
            self._clean_review_counts(cleaned)
        self.clean_availability(cleaned)
        clean_dietary(self, cleaned)
        if not cleaned.get("travelling_with_team"):
            self._errors.pop("team_name", None)
            cleaned["team_name"] = ""
        elif not cleaned.get("team_name") and "team_name" not in self._errors:
            self.add_error("team_name", _("Enter the name of the team."))
        self.clean_times(cleaned)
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
            self.add_error(None, _(TOO_FEW) % {"minimum": MIN_TOTAL})

    def review_counts(self) -> dict:
        """``{document: count or None}`` of the documents of the wished leagues."""
        return self.review_values(self.review_shown)

    def wishes(self) -> list[Role]:
        """The wished roles, best first."""
        return list(self.cleaned_data.get("wish_roles") or [])

    def preference(self) -> list[str] | None:
        """Where they would like to help (``core.people.groups``); None when it was not asked."""
        if "preferred_groups" not in self.fields:
            return None
        return self.cleaned_data.get("preferred_groups") or []

    def details(self) -> dict:
        """The application fields stored on the person as sent (those the form asked for)."""
        return {name: self.cleaned_data[name] for name in DETAILS if name in self.cleaned_data}
